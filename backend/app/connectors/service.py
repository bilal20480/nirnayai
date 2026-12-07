"""Data connectors orchestration (Feature 4)."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, select

from app.connectors import bureau as B
from app.connectors import ledger as LG
from app.connectors.aa_crypto import EphemeralKeys, KeyMaterial
from app.connectors.models import (
    AaNotification,
    BureauEnquiry,
    ConnectorBlob,
    CreditReport,
    DataConsent,
    FinAccount,
    FinTransaction,
    GstReturn,
    TaxCredit,
    Tradeline,
)
from app.connectors.sim import SimAis, SimBureau, SimFip, SimGsp
from app.core.auth import Principal
from app.core.config import Settings
from app.core.crypto import BlindIndexer, Cipher
from app.core.db import Database
from app.core.errors import ApiError, Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import today_ist, utcnow
from app.documents.checks import name_score
from app.documents.models import BankTransaction, Document, DocumentField
from app.documents.pipeline import release_blob, store_blob
from app.documents.storage import BlobStore
from app.events.outbox import emit
from app.intake.enums import ApplicationStatus, ConsentPurpose
from app.intake.models import Applicant, Application, Consent
from app.kyc.otp import OtpService
from app.kyc.providers import Registry

OPEN = frozenset({ApplicationStatus.SUBMITTED.value, ApplicationStatus.IN_PROCESSING.value})


class BadSignature(ApiError):
    status, code, title = 401, "bad_signature", "Signature check failed"


class ConnectorService:
    def __init__(self, db: Database, cipher: Cipher, indexer: BlindIndexer, blobs: BlobStore, otp: OtpService,
                 settings: Settings, queue, registry: Registry | None = None) -> None:
        self.db, self.cipher, self.indexer, self.blobs, self.otp, self.settings, self.queue = db, cipher, indexer, blobs, otp, settings, queue
        reg = registry or Registry()
        self.fip, self.bureau, self.gsp, self.ais = SimFip(reg), SimBureau(reg), SimGsp(reg), SimAis(reg)
        self.bureau_calls = 0

    # ------------------------------------------------------------------ helpers
    def _ctx(self, s, p: Principal, applicant_id: uuid.UUID, *, write: bool = True) -> tuple[Application, Applicant]:
        a = s.get(Applicant, applicant_id)
        app = s.get(Application, a.application_id) if a else None
        if a is None or app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Applicant not found.")
        if write and app.status not in OPEN:
            raise Conflict("Data can be fetched for submitted, open applications only.")
        return app, a

    @staticmethod
    def _consent_ok(s, a: Applicant, purpose: ConsentPurpose) -> None:
        row = s.scalar(select(Consent).where(Consent.applicant_id == a.id, Consent.purpose == purpose.value)
                       .order_by(Consent.created_at.desc(), Consent.id.desc()).limit(1))
        if not (row and row.granted):
            raise Forbidden(f"Consent '{purpose.value.replace('_', ' ').lower()}' is needed from this applicant first.",
                            extra={"consent": purpose.value})

    def _pan(self, a: Applicant) -> str:
        if not a.pan_enc:
            raise Conflict("Add the applicant's PAN first.")
        return self.cipher.decrypt(a.pan_enc)

    # ------------------------------------------------------------------ Account Aggregator
    def aa_create(self, p: Principal, applicant_id: uuid.UUID, months: int = 12) -> dict[str, Any]:
        if not 3 <= months <= 24:
            raise Unprocessable("Choose between 3 and 24 months of statements.")
        with self.db.session() as s:
            app, a = self._ctx(s, p, applicant_id)
            self._consent_ok(s, a, ConsentPurpose.ACCOUNT_AGGREGATOR)
            today = today_ist()
            start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
            for _ in range(months - 1):
                start = (start - timedelta(days=1)).replace(day=1)
            handle = "AAH-" + secrets.token_urlsafe(18)
            artefact = {
                "ver": "2.0.0", "consentStart": utcnow().isoformat(), "consentExpiry": (utcnow() + timedelta(days=1)).isoformat(),
                "consentMode": "STORE", "fetchType": "ONETIME", "consentTypes": ["PROFILE", "SUMMARY", "TRANSACTIONS"],
                "fiTypes": ["DEPOSIT"], "DataConsumer": {"id": "NIRNAY-FIU", "type": "FIU"},
                "Customer": {"id": f"{(a.full_name or 'customer').split()[0].lower()}@nirnay-aa-sim"},
                "Purpose": {"code": self.settings.aa_purpose_code, "refUri": f"https://api.rebit.org.in/aa/purpose/{self.settings.aa_purpose_code}.xml",
                            "text": "Loan underwriting", "Category": {"type": "Lending"}},
                "FIDataRange": {"from": f"{start.isoformat()}T00:00:00Z", "to": f"{today.isoformat()}T00:00:00Z"},
                "DataLife": {"unit": "MONTH", "value": 6}, "Frequency": {"unit": "HOUR", "value": 1},
            }
            c = DataConsent(application_id=app.id, applicant_id=a.id, source="AA", handle=handle, status="PENDING",
                            purpose=self.settings.aa_purpose_code, artefact=artefact, data_from=start, data_to=today, created_by=p.user_id)
            s.add(c)
            s.flush()
            return {"consent_id": str(c.id), "handle": handle, "redirect_url": f"/sim/aa/{handle}", "artefact": artefact}

    # --- simulated AA app (customer side) ---
    def sim_aa_view(self, handle: str) -> dict[str, Any]:
        with self.db.session() as s:
            c = s.scalar(select(DataConsent).where(DataConsent.handle == handle))
            if c is None:
                raise NotFound("Consent request not found.")
            a = s.get(Applicant, c.applicant_id)
            pan = self._pan(a)
            return {"handle": handle, "status": c.status, "fiu": "NIRNAY (Hero Housing Finance)", "purpose": c.artefact["Purpose"]["text"],
                    "range": c.artefact["FIDataRange"], "data_life": c.artefact["DataLife"], "accounts": self.fip.linked_accounts(pan)}

    def sim_aa_decide(self, handle: str, approve: bool) -> dict[str, Any]:
        """What the AA does after the customer decides: send a signed notification to the FIU."""
        body = {"ver": "2.0.0", "txnid": str(uuid.uuid4()), "notificationId": "N-" + secrets.token_hex(8),
                "Notifier": {"type": "AA", "id": "AA-SIM"},
                "ConsentStatusNotification": {"consentHandle": handle, "consentStatus": "ACTIVE" if approve else "REJECTED"}}
        raw = json.dumps(body, separators=(",", ":")).encode()
        return self.notification(raw, self.sign(raw))

    def sign(self, raw: bytes) -> str:
        return hmac.new(self.settings.aa_notification_secret.encode(), raw, hashlib.sha256).hexdigest()

    # --- FIU side ---
    def notification(self, raw: bytes, signature: str | None) -> dict[str, Any]:
        if not signature or not hmac.compare_digest(self.sign(raw), signature):
            raise BadSignature("Notification signature is missing or wrong.")
        body = json.loads(raw)
        nid = body.get("notificationId")
        info = body.get("ConsentStatusNotification") or {}
        handle, status = info.get("consentHandle"), info.get("consentStatus")
        if not nid or not handle or status not in ("ACTIVE", "REJECTED", "REVOKED", "EXPIRED"):
            raise Unprocessable("Unsupported notification.")
        with self.db.session() as s:
            if s.get(AaNotification, nid) is not None:
                return {"status": "duplicate-ignored"}
            s.add(AaNotification(notification_id=nid, handle=handle, kind=status))
            c = s.scalar(select(DataConsent).where(DataConsent.handle == handle))
            if c is None:
                raise NotFound("Unknown consent handle.")
            if status == "ACTIVE" and c.status == "PENDING":
                c.status, c.approved_at = "ACTIVE", utcnow()
                self.queue.enqueue(s, "aa_fetch", {"consent_id": str(c.id)}, priority=2)
            elif status in ("REJECTED", "REVOKED", "EXPIRED"):
                c.status = status
                c.message = {"REJECTED": "You declined the request in the AA app."}.get(status)
            return {"status": "accepted", "consent_status": c.status}

    def aa_fetch(self, payload: dict[str, Any]) -> str:
        """Job: FI request → (simulated FIP encrypts) → fetch → decrypt → parse → ledger."""
        cid = uuid.UUID(payload["consent_id"])
        with self.db.session() as s:
            c = s.get(DataConsent, cid)
            if c is None or c.status != "ACTIVE":
                return "skipped"
            a = s.get(Applicant, c.applicant_id)
            pan = self._pan(a)
            app_id, aid, dfrom, dto = c.application_id, a.id, c.data_from, c.data_to
        fiu = EphemeralKeys()
        fip = EphemeralKeys()  # lives at the FIP; we only see its public KeyMaterial
        plaintext = json.dumps(self.fip.fi_data(pan, dfrom, dto)).encode()
        encrypted = fip.encrypt(plaintext, fiu.material)  # FIP side
        fi = json.loads(fiu.decrypt(encrypted, KeyMaterial(**{k: v for k, v in fip.material.__dict__.items()})))  # FIU side
        meta, rows = LG.parse_rebit_deposit(fi)
        number = fi["account"]["_number"]
        with self.db.session() as s:
            c = s.get(DataConsent, cid)
            acct = LG.upsert_account(s, application_id=app_id, applicant_id=aid, account_hmac=self.indexer.index(number, purpose="account"),
                                     masked=meta["masked"], bank=fi["account"].get("_bank"), ifsc=meta["ifsc"], account_type=meta["type"],
                                     holder=meta["holder"], source="AA", summary={"current_balance": meta["current_balance"], "status": meta["status"],
                                                                                  "opening_balance": fi["account"].get("_opening_balance")})
            ins, dup = LG.ingest(s, acct, rows, "AA")
            life = utcnow() + timedelta(days=30 * int(c.artefact["DataLife"]["value"]))
            acct.retain_until = max(acct.retain_until or life, life)
            sha = store_blob(s, self.blobs, encrypted.encode(), "application/octet-stream")
            s.add(ConnectorBlob(consent_id=c.id, kind="AA_FI_ENCRYPTED", blob_sha256=sha, retain_until=life))
            c.status, c.data_life_until, c.message = "FETCHED", life, f"{ins} transactions received ({dup} already known)."
            emit(s, "data.aa_fetched", app_id, {"application_id": str(app_id), "applicant_id": str(aid), "inserted": ins, "duplicates": dup})
        return "FETCHED"

    def revoke(self, p: Principal, consent_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            c = s.get(DataConsent, consent_id)
            if c is None:
                raise NotFound("Consent not found.")
            self._ctx(s, p, c.applicant_id, write=False)
            c.status, c.revoked_at = "REVOKED", utcnow()
            removed = self._delete_source_data(s, c)
            emit(s, "data.consent_revoked", c.application_id, {"consent_id": str(c.id), "source": c.source, "by": p.user_id})
            return {"status": "REVOKED", "deleted": removed}

    def _delete_source_data(self, s, c: DataConsent) -> int:
        n = 0
        if c.source == "AA":
            for acct in s.scalars(select(FinAccount).where(FinAccount.applicant_id == c.applicant_id)):
                n += s.execute(delete(FinTransaction).where(FinTransaction.account_id == acct.id, FinTransaction.source == "AA")).rowcount or 0
                acct.sources = [x for x in acct.sources if x != "AA"]
                if not acct.sources:
                    s.delete(acct)
            for b in s.scalars(select(ConnectorBlob).where(ConnectorBlob.consent_id == c.id)):
                release_blob(s, self.blobs, b.blob_sha256)
                s.delete(b)
        elif c.source == "BUREAU":
            for r in s.scalars(select(CreditReport).where(CreditReport.applicant_id == c.applicant_id)):
                release_blob(s, self.blobs, r.blob_sha256)
                s.delete(r)
                n += 1
        elif c.source == "GST":
            n = s.execute(delete(GstReturn).where(GstReturn.applicant_id == c.applicant_id)).rowcount or 0
        elif c.source == "ITR":
            n = s.execute(delete(TaxCredit).where(TaxCredit.applicant_id == c.applicant_id)).rowcount or 0
        return n

    # ------------------------------------------------------------------ uploaded statements → ledger
    def ingest_document(self, event: dict[str, Any]) -> None:
        """Outbox subscriber: a processed bank statement (Feature 2) joins the unified ledger."""
        p = event.get("payload", {})
        if p.get("detected_type") != "BANK_STATEMENT" or p.get("status") not in ("VERIFIED", "NEEDS_REVIEW"):
            return
        with self.db.session() as s:
            doc = s.get(Document, uuid.UUID(p["document_id"]))
            if doc is None or doc.applicant_id is None:
                return
            fields = {f.name: f for f in s.scalars(select(DocumentField).where(DocumentField.document_id == doc.id))}
            acct_f = fields.get("account_no")
            if not acct_f or not acct_f.value_enc:
                return
            number = self.cipher.decrypt(acct_f.value_enc)
            acct = LG.upsert_account(s, application_id=doc.application_id, applicant_id=doc.applicant_id,
                                     account_hmac=self.indexer.index(number, purpose="account"), masked="X" * (len(number) - 4) + number[-4:],
                                     bank=(fields.get("bank").value if fields.get("bank") else None),
                                     ifsc=(fields.get("ifsc").value if fields.get("ifsc") else None), account_type=None, holder=None, source="DOCUMENT")
            rows = [{"date": date.fromisoformat(t.txn_date), "direction": "CREDIT" if t.credit_paise else "DEBIT",
                     "amount": t.credit_paise or t.debit_paise, "balance": t.balance_paise, "narration": t.narration}
                    for t in s.scalars(select(BankTransaction).where(BankTransaction.document_id == doc.id).order_by(BankTransaction.row_no))
                    if t.reconciled]
            LG.ingest(s, acct, rows, "DOCUMENT")

    # ------------------------------------------------------------------ bureau
    def bureau_pull(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app, a = self._ctx(s, p, applicant_id)
            self._consent_ok(s, a, ConsentPurpose.BUREAU_PULL)
            recent = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id,
                                                         CreditReport.pulled_at > utcnow() - timedelta(days=self.settings.bureau_reuse_days))
                              .order_by(CreditReport.pulled_at.desc()).limit(1))
            if recent:
                return {"reused": True, "report_id": str(recent.id), "score": recent.score, "features": recent.features}
            pan = self._pan(a)
            today = today_ist()
            self.bureau_calls += 1
            report = self.bureau.report(pan, today)
            c = DataConsent(application_id=app.id, applicant_id=a.id, source="BUREAU", handle="BUR-" + secrets.token_urlsafe(12),
                            status="FETCHED" if report else "FAILED", purpose="CREDIT_ASSESSMENT", artefact={"bureau": self.bureau.name},
                            created_by=p.user_id, data_life_until=utcnow() + timedelta(days=self.settings.credit_info_retention_days))
            s.add(c)
            if report is None:
                c.message = "No credit history found (new to credit)."
                return {"reused": False, "report_id": None, "score": None, "features": {"no_hit": True}}
            feats, tls = B.features(report, today)
            feats["name_match"] = round(name_score(report["name"], a.full_name or ""), 1)
            sha = store_blob(s, self.blobs, self.cipher.encrypt(json.dumps(report)).encode(), "application/json")
            now = utcnow()
            r = CreditReport(application_id=app.id, applicant_id=a.id, bureau=self.bureau.name, score=report.get("score"),
                             control_number=report["controlNumber"], blob_sha256=sha, features=feats, pulled_at=now,
                             retain_until=now + timedelta(days=self.settings.credit_info_retention_days))
            s.add(r)
            s.flush()
            for t in tls:
                s.add(Tradeline(report_id=r.id, lender=t["lender"], account_type=t["type"], ownership=t["ownership"], secured=t["secured"],
                                sanctioned_paise=t["sanctioned"] * 100, outstanding_paise=t["outstanding"] * 100, emi_paise=(t.get("emi") or 0) * 100,
                                opened_on=date.fromisoformat(t["opened"]), closed_on=date.fromisoformat(t["closed"]) if t.get("closed") else None,
                                dpd_grid=t["dpd"], max_dpd_12m=t["max_dpd_12m"], max_dpd_24m=t["max_dpd_24m"], status=t["status"]))
            for e in report.get("enquiries", []):
                s.add(BureauEnquiry(report_id=r.id, enquired_on=date.fromisoformat(e["date"]), member=e["member"], purpose=e["purpose"],
                                    amount_paise=e["amount"] * 100))
            emit(s, "data.bureau_pulled", app.id, {"application_id": str(app.id), "applicant_id": str(a.id), "score": r.score})
            return {"reused": False, "report_id": str(r.id), "score": r.score, "features": feats}

    # ------------------------------------------------------------------ GST and income tax (OTP consent)
    def otp_start(self, p: Principal, applicant_id: uuid.UUID, kind: str) -> dict[str, Any]:
        purpose = {"gst": ConsentPurpose.GST_RETURNS, "tax": ConsentPurpose.INCOME_TAX_RECORDS}[kind]
        with self.db.session() as s:
            _, a = self._ctx(s, p, applicant_id)
            self._consent_ok(s, a, purpose)
            pan = self._pan(a)
            if kind == "gst" and not (self.gsp.gstin_for(pan) or (a.employment or {}).get("gstin")):
                raise Conflict("No GST registration found for this PAN.")
        mobile = (self.fip.registry.by_pan.get(pan) or {}).get("mobile") or "0000000000"
        return self.otp.send(kind, str(applicant_id), f"{mobile[:2]}XXXXXX{mobile[-2:]}")

    def otp_verify(self, p: Principal, applicant_id: uuid.UUID, kind: str, code: str) -> dict[str, Any]:
        self.otp.verify(kind, str(applicant_id), code)
        today = today_ist()
        with self.db.session() as s:
            app, a = self._ctx(s, p, applicant_id)
            pan = self._pan(a)
            c = DataConsent(application_id=app.id, applicant_id=a.id, source="GST" if kind == "gst" else "ITR",
                            handle=f"{kind.upper()}-" + secrets.token_urlsafe(12), status="FETCHED", purpose="CREDIT_ASSESSMENT",
                            artefact={"provider": self.gsp.name if kind == "gst" else self.ais.name}, created_by=p.user_id,
                            approved_at=utcnow(), data_life_until=utcnow() + timedelta(days=183))
            s.add(c)
            n = 0
            if kind == "gst":
                for r in self.gsp.returns(pan, today):
                    if s.scalar(select(GstReturn.id).where(GstReturn.gstin == r["gstin"], GstReturn.period == r["period"], GstReturn.form == r["form"])):
                        continue
                    s.add(GstReturn(applicant_id=a.id, gstin=r["gstin"], period=r["period"], form=r["form"],
                                    taxable_turnover_paise=r["taxable_turnover"] * 100, tax_paid_paise=r["tax_paid"] * 100,
                                    filed_on=date.fromisoformat(r["filed_on"]), due_on=date.fromisoformat(r["due_on"])))
                    n += 1
            else:
                for r in self.ais.credits(pan, today):
                    if s.scalar(select(TaxCredit.id).where(TaxCredit.applicant_id == a.id, TaxCredit.assessment_year == r["assessment_year"],
                                                           TaxCredit.deductor_tan == r["deductor_tan"], TaxCredit.section == r["section"])):
                        continue
                    s.add(TaxCredit(applicant_id=a.id, assessment_year=r["assessment_year"], deductor_tan=r["deductor_tan"],
                                    deductor_name=r["deductor_name"], section=r["section"], amount_paid_paise=r["amount_paid"] * 100,
                                    tds_paise=r["tds"] * 100))
                    n += 1
            c.message = f"{n} records received."
            emit(s, f"data.{kind}_fetched", app.id, {"application_id": str(app.id), "applicant_id": str(a.id), "records": n})
            return {"records": n}

    # ------------------------------------------------------------------ read model
    def overview(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")
            out = []
            for a in app.applicants:
                consents = s.scalars(select(DataConsent).where(DataConsent.applicant_id == a.id).order_by(DataConsent.created_at.desc())).all()
                accts = s.scalars(select(FinAccount).where(FinAccount.applicant_id == a.id)).all()
                months = LG.monthly(s, [x.id for x in accts])
                report = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id).order_by(CreditReport.pulled_at.desc()).limit(1))
                gst = s.scalars(select(GstReturn).where(GstReturn.applicant_id == a.id, GstReturn.form == "GSTR3B").order_by(GstReturn.period)).all()
                gst1 = {g.period: g.taxable_turnover_paise for g in s.scalars(select(GstReturn).where(GstReturn.applicant_id == a.id, GstReturn.form == "GSTR1"))}
                tax = s.scalars(select(TaxCredit).where(TaxCredit.applicant_id == a.id).order_by(TaxCredit.assessment_year)).all()
                entry: dict[str, Any] = {
                    "applicant_id": str(a.id), "name": a.full_name,
                    "consents": [{"id": str(c.id), "source": c.source, "status": c.status, "created_at": c.created_at.isoformat(),
                                  "message": c.message, "data_life_until": c.data_life_until.isoformat() if c.data_life_until else None,
                                  "redirect_url": f"/sim/aa/{c.handle}" if c.source == "AA" and c.status == "PENDING" else None} for c in consents],
                    "accounts": [{"id": str(x.id), "bank": x.bank, "masked": x.masked_number, "type": x.account_type, "sources": x.sources,
                                  "summary": x.summary} for x in accts],
                    "monthly": months,
                    "bureau": None, "gst": None, "tax": [],
                }
                if report:
                    entry["bureau"] = {"score": report.score, "pulled_at": report.pulled_at.isoformat(), "bureau": report.bureau,
                                       "features": report.features if p.is_staff else {"score": report.score}}
                    if p.is_staff:
                        entry["bureau"]["tradelines"] = [{"lender": t.lender, "type": t.account_type, "status": t.status,
                                                          "outstanding": t.outstanding_paise / 100, "emi": t.emi_paise / 100,
                                                          "max_dpd_12m": t.max_dpd_12m, "dpd": t.dpd_grid[:12]}
                                                         for t in s.scalars(select(Tradeline).where(Tradeline.report_id == report.id))]
                if gst:
                    last12 = gst[-12:]
                    turnover = sum(g.taxable_turnover_paise for g in last12)
                    delays = [(g.filed_on - g.due_on).days for g in gst if g.filed_on]
                    gap = [abs(gst1.get(g.period, g.taxable_turnover_paise) - g.taxable_turnover_paise) / g.taxable_turnover_paise
                           for g in last12 if g.taxable_turnover_paise]
                    prev12 = sum(g.taxable_turnover_paise for g in gst[-24:-12]) or None
                    entry["gst"] = {"gstin": gst[0].gstin, "months": len(gst), "turnover_12m": turnover / 100,
                                    "growth": round(turnover / prev12 - 1, 3) if prev12 else None,
                                    "late_filings": sum(d > 0 for d in delays), "max_delay_days": max(delays, default=0),
                                    "gstr1_vs_3b_max_gap": round(max(gap, default=0), 3),
                                    "series": [{"period": g.period, "turnover": g.taxable_turnover_paise / 100} for g in last12]}
                entry["tax"] = [{"ay": t.assessment_year, "deductor": t.deductor_name, "tan": t.deductor_tan, "amount": t.amount_paid_paise / 100,
                                 "tds": t.tds_paise / 100} for t in tax]
                out.append(entry)
            return {"application_id": str(app.id), "applicants": out}

    # ------------------------------------------------------------------ retention
    def purge(self) -> int:
        now = utcnow()
        n = 0
        with self.db.session() as s:
            for r in s.scalars(select(CreditReport).where(CreditReport.retain_until < now)):
                release_blob(s, self.blobs, r.blob_sha256)
                s.delete(r)
                n += 1
            for b in s.scalars(select(ConnectorBlob).where(ConnectorBlob.retain_until < now)):
                release_blob(s, self.blobs, b.blob_sha256)
                s.delete(b)
                n += 1
            for acct in s.scalars(select(FinAccount).where(FinAccount.retain_until < now)):
                s.delete(acct)
                n += 1
        return n
