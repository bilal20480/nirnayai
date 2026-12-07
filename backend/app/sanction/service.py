"""Sanction packages: issue KFS + sanction letter from the accepted offer, OTP e-signature bound to the
PDF hash, cooling-off exit, integrity check (docs/14 §3)."""

from __future__ import annotations

import hashlib
import threading
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.core.auth import Principal
from app.core.crypto import Cipher, mask_mobile
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import today_ist, utcnow
from app.decision.models import CreditDecision
from app.events.outbox import emit
from app.fraud import keys as K
from app.intake.models import Application
from app.intake.service import IntakeService
from app.kyc.otp import OtpService, SmsGateway
from app.offers.models import OfferAcceptance
from app.property.models import Collateral
from app.sanction import documents as D
from app.sanction.models import SanctionPackage

PURPOSE = "sanction"


class SanctionService:
    def __init__(self, db: Database, cipher: Cipher, otp: OtpService, sms: SmsGateway, intake: IntakeService, env: str = "dev") -> None:
        self.db, self.cipher, self.otp, self.sms, self.intake, self.env = db, cipher, otp, sms, intake, env
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ issue
    def issue(self, app_id: uuid.UUID) -> SanctionPackage | None:
        with self.db.session() as s:
            row = s.get(SanctionPackage, app_id)
            if row is not None:
                return row
            app = s.get(Application, app_id)
            acc = s.scalar(select(OfferAcceptance).where(OfferAcceptance.application_id == app_id))
            dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app_id))
            if app is None or acc is None or dec is None or app.status != "APPROVED":
                return None
            prop = app.property or {}
            addr = prop.get("address") or {}
            col = s.get(Collateral, app_id)
            ctx = {"case_no": app.case_no, "borrowers": [{"name": a.full_name, "role": a.role} for a in app.applicants],
                   "property": ", ".join(x for x in (addr.get("line1"), addr.get("city"), addr.get("pincode")) if x) or "the property",
                   "terms": acc.terms, "conditions": [c.get("message") or c.get("title") for c in dec.conditions], "authority": dec.authority,
                   "emi_day": app.emi_day, "stage_pct": col.construction_stage_pct if col else None, "occupancy": prop.get("occupancy")}
            doc = D.build(ctx, today_ist())
            pdf = D.pdf(doc)
            row = SanctionPackage(application_id=app_id, decision_id=dec.id, status="ISSUED", document=doc, pdf=pdf,
                                  pdf_sha256=hashlib.sha256(pdf).hexdigest(), terms_sha256=acc.terms_sha256,
                                  valid_until=utcnow() + timedelta(days=D.VALIDITY_DAYS))
            s.add(row)
            emit(s, "sanction.issued", app_id, {"application_id": str(app_id), "pdf_sha256": row.pdf_sha256})
            s.flush()
            return row

    # ------------------------------------------------------------------ read
    def _load(self, s, p: Principal, app_id: uuid.UUID) -> tuple[Application, SanctionPackage]:
        app = s.get(Application, app_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Application not found.")
        row = s.get(SanctionPackage, app_id)
        if row is None:
            raise NotFound("No sanction letter has been issued yet. Accept an offer first.")
        return app, row

    def view(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self.issue(app_id)
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            now = utcnow()
            if row.status == "ISSUED" and row.valid_until < now:
                row.status = "EXPIRED"
            can_exit = row.status == "SIGNED" and row.cooling_off_until is not None and now <= row.cooling_off_until and app.status == "SANCTIONED"
            return {"status": row.status, "application_status": app.status, "document": row.document, "pdf_sha256": row.pdf_sha256,
                    "terms_sha256": row.terms_sha256, "issued_at": row.issued_at.isoformat(), "valid_until": row.valid_until.isoformat(),
                    "signed_at": row.signed_at.isoformat() if row.signed_at else None, "signature": row.signature,
                    "cooling_off_until": row.cooling_off_until.isoformat() if row.cooling_off_until else None,
                    "can_sign": not p.is_staff and row.status == "ISSUED" and app.status == "APPROVED", "can_exit": not p.is_staff and can_exit,
                    "policy_version": D.POLICY_VERSION}

    def pdf(self, p: Principal, app_id: uuid.UUID) -> tuple[bytes, str]:
        self.issue(app_id)
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            return row.pdf, f"{app.case_no}-sanction-kfs.pdf"

    # ------------------------------------------------------------------ sign
    def _mobile(self, app: Application) -> str:
        primary = next((a for a in app.applicants if a.role == "PRIMARY"), None)
        m = K.mobile(self.cipher.decrypt(primary.mobile_enc)) if primary and primary.mobile_enc else None
        if not m:
            raise Conflict("No mobile number on the application to send the signing code to.")
        return m

    def send_code(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can sign the sanction letter.")
        self.issue(app_id)
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "ISSUED" or row.valid_until < utcnow():
                raise Conflict(f"This sanction letter is {row.status.lower()} and cannot be signed.")
            mobile = self._mobile(app)
        return self.otp.send(PURPOSE, str(app_id), mask_mobile(mobile))

    def sign(self, p: Principal, app_id: uuid.UUID, code: str, consent: bool, *, ip: str | None, user_agent: str | None) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can sign the sanction letter.")
        if not consent:
            raise Unprocessable("Confirm that you have read the Key Facts Statement and the sanction letter.",
                                errors=[{"field": "consent", "message": "Tick the confirmation."}])
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if row.status != "ISSUED" or app.status != "APPROVED" or row.valid_until < utcnow():
                raise Conflict(f"This sanction letter is {row.status.lower()} and cannot be signed.")
            mobile = self._mobile(app)
        self.otp.verify(PURPOSE, str(app_id), code)
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            if hashlib.sha256(row.pdf).hexdigest() != row.pdf_sha256:
                raise Conflict("The document failed its integrity check; it cannot be signed.")
            now = utcnow()
            row.signature = {"method": "OTP", "signer": p.user_id, "mobile": mask_mobile(mobile), "pdf_sha256": row.pdf_sha256,
                             "terms_sha256": row.terms_sha256, "ip": ip, "user_agent": (user_agent or "")[:300] or None, "at": now.isoformat(),
                             "statement": "I have read and accept the Key Facts Statement and the sanction letter."}
            row.status, row.signed_at, row.cooling_off_until = "SIGNED", now, now + timedelta(days=D.COOLING_OFF_DAYS)
            self.intake._transition(s, app, "sanction", p, "Sanction letter and KFS signed")
            emit(s, "sanction.signed", app_id, {"application_id": str(app_id), "pdf_sha256": row.pdf_sha256})
        return self.view(p, app_id)

    def exit(self, p: Principal, app_id: uuid.UUID, reason: str | None) -> dict[str, Any]:
        if p.is_staff:
            raise Forbidden("Only the applicant can exit during the cooling-off period.")
        with self.db.session() as s:
            app, row = self._load(s, p, app_id)
            now = utcnow()
            if row.status != "SIGNED" or app.status != "SANCTIONED":
                raise Conflict("There is no signed sanction to exit.")
            if row.cooling_off_until is None or now > row.cooling_off_until:
                raise Conflict("The cooling-off period has ended.")
            row.status, row.exited_at = "EXITED", now
            self.intake._transition(s, app, "withdraw", p, "Exited in the cooling-off period" + (f": {reason.strip()[:200]}" if reason and reason.strip() else ""))
            emit(s, "sanction.exited", app_id, {"application_id": str(app_id)})
        return self.view(p, app_id)

    def verify(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            _app, row = self._load(s, p, app_id)
            pdf_ok = hashlib.sha256(row.pdf).hexdigest() == row.pdf_sha256
            acc = s.scalar(select(OfferAcceptance).where(OfferAcceptance.application_id == app_id))
            terms_ok = acc is not None and acc.terms_sha256 == row.terms_sha256
            sig_ok = row.signature is None or row.signature.get("pdf_sha256") == row.pdf_sha256
            return {"valid": pdf_ok and terms_ok and sig_ok, "checks": [
                {"check": "PDF unchanged", "ok": pdf_ok}, {"check": "terms match the accepted offer", "ok": terms_ok},
                {"check": "signature covers this PDF", "ok": sig_ok}]}

    def dev_code(self, app_id: uuid.UUID) -> str | None:
        if self.env == "prod":
            raise NotFound("Not available.")
        return self.sms.outbox.get((PURPOSE, self.otp.subject_key(PURPOSE, str(app_id))))

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        return sum(1 for a in dirty if self.issue(uuid.UUID(a)) is not None)
