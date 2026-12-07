"""Gathers verified facts for an application, runs the pure engine, keeps versioned snapshots.

Snapshots are content-addressed: the canonical JSON of all inputs is hashed; an unchanged hash
returns the stored result (O(1)). Data events mark applications dirty and are coalesced so a
burst of events costs one recompute (docs/05 §3.2–3.3).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import threading
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, select
from sqlalchemy.orm import Mapped, mapped_column

from app.connectors import ledger as LG
from app.connectors.models import CreditReport, FinAccount, FinTransaction, GstReturn, TaxCredit, Tradeline
from app.core.auth import Principal
from app.core.crypto import Cipher
from app.core.db import Base, Database
from app.core.errors import NotFound, Unprocessable
from app.core.time import today_ist, utcnow
from app.core.types import UTCDateTime
from app.documents.enums import DocStatus
from app.documents.extract import to_paise
from app.documents.models import Document, DocumentField
from app.eligibility import engine as E
from app.eligibility import policy as EP
from app.intake import validators as V
from app.intake.models import Applicant, Application, new_id
from app.property.models import Collateral


class EligibilityAssessment(Base):
    __tablename__ = "eligibility_assessments"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    inputs_hash: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(40))
    trigger: Mapped[str] = mapped_column(String(48))
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_elig_app", "application_id", "created_at"),)


TRIGGERS = ("data.aa_fetched", "data.bureau_pulled", "data.gst_fetched", "data.tax_fetched", "document.processed", "document.corrected",
            "data.consent_revoked", "property.valued")


class EligibilityService:
    def __init__(self, db: Database, cipher: Cipher) -> None:
        self.db, self.cipher = db, cipher
        self._dirty: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ facts
    def _facts(self, s, app: Application) -> tuple[E.CaseFacts, list[E.ApplicantFacts]]:
        prop = app.property or {}
        case = E.CaseFacts(app.product, app.amount_paise or 0, app.tenure_months or 0, bool(prop.get("identified")),
                           prop.get("property_type"), prop.get("value"), prop.get("stamp_duty_and_registration"))
        col = s.get(Collateral, app.id)  # Feature 6: verified collateral value replaces the declared value
        if col is not None:
            case.property_value, case.property_basis = col.ltv_value_paise, f"{col.status.lower()} valuation: {col.basis}"
        today = today_ist()
        current_month = today.strftime("%Y-%m")
        people = []
        for a in app.applicants:
            pers, emp, fin = a.personal or {}, a.employment or {}, a.financials or {}
            dob = pers.get("date_of_birth")
            f = E.ApplicantFacts(applicant_id=str(a.id), name=a.full_name or "Applicant", role=a.role,
                                 employment_type=emp.get("employment_type"), age=V.age_on(date.fromisoformat(dob), today) if dob else None,
                                 retirement_age=emp.get("retirement_age"), declared_net=fin.get("net_monthly_income") or 0,
                                 declared_obligations=[{"type": o.get("type"), "lender": o.get("lender"), "emi": o.get("emi") or 0,
                                                        "outstanding": o.get("outstanding") or 0, "months_remaining": o.get("months_remaining")}
                                                       for o in fin.get("obligations") or []])
            # documents (Feature 2): verified salary slips and ITRs
            docs = s.scalars(select(Document).where(Document.applicant_id == a.id, Document.status.in_([DocStatus.VERIFIED.value, DocStatus.NEEDS_REVIEW.value]),
                                                    Document.detected_type.in_(["SALARY_SLIP", "ITR"]))).all()
            for d in docs:
                fields = {x.name: x for x in s.scalars(select(DocumentField).where(DocumentField.document_id == d.id))}
                if d.detected_type == "SALARY_SLIP" and "net_pay" in fields:
                    v = to_paise(fields["net_pay"].value or "")
                    if v:
                        f.slips_net.append(v)
                if d.detected_type == "ITR" and "gross_total_income" in fields and "assessment_year" in fields:
                    v = to_paise(fields["gross_total_income"].value or "")
                    if v:
                        f.itr_incomes.append((fields["assessment_year"].value, v))
            # bank ledger (Feature 4)
            accts = s.scalars(select(FinAccount).where(FinAccount.applicant_id == a.id)).all()
            if accts:
                months = LG.monthly(s, [x.id for x in accts])
                by_month: dict[str, dict[str, int]] = {}
                for m in months:
                    agg = by_month.setdefault(m["month"], {"salary": 0, "bounces": 0})
                    agg["salary"] += m["salary"]
                    agg["bounces"] += m["bounces"]
                complete = sorted(k for k in by_month if k < current_month)
                f.bank_salary = [by_month[k]["salary"] for k in complete][-EP.SALARY_WINDOW_MONTHS:]
                f.bank_months = len(complete)
                f.bounces_6m = sum(by_month[k]["bounces"] for k in complete[-EP.BOUNCE_LOOKBACK_MONTHS:])
                f.abb = self._abb(s, [x.id for x in accts], complete[-12:])
            # bureau, tax, GST (Feature 4)
            rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id).order_by(CreditReport.pulled_at.desc()).limit(1))
            if rep:
                live = [t.lender for t in s.scalars(select(Tradeline).where(Tradeline.report_id == rep.id, Tradeline.closed_on.is_(None)))]
                f.bureau = {"total_emi": (rep.features.get("total_emi") or 0) * 100, "card_balance": (rep.features.get("card_balance") or 0) * 100,
                            "live_lenders": live, "score": rep.score}
            tax = s.scalars(select(TaxCredit).where(TaxCredit.applicant_id == a.id).order_by(TaxCredit.assessment_year.desc())).all()
            if tax:
                latest = tax[0].assessment_year
                f.ais_annual = sum(t.amount_paid_paise for t in tax if t.assessment_year == latest and t.section == "192") or None
            gst = s.scalars(select(GstReturn).where(GstReturn.applicant_id == a.id, GstReturn.form == "GSTR3B").order_by(GstReturn.period.desc()).limit(12)).all()
            if gst:
                f.gst_turnover_12m = sum(g.taxable_turnover_paise for g in gst)
            people.append(f)
        return case, people

    @staticmethod
    def _abb(s, account_ids: list[uuid.UUID], months: list[str]) -> int | None:
        """Average of the balance on the 5th, 15th and 25th of each month (last balance on or
        before the day). One ordered fetch per account, then binary search: O(t + p·log t)."""
        if not months:
            return None
        points = [date(int(m[:4]), int(m[5:]), d) for m in months for d in EP.ABB_DAYS]
        totals = [0] * len(points)
        seen = [False] * len(points)
        for acct in account_ids:
            rows = s.execute(select(FinTransaction.txn_date, FinTransaction.balance_paise).where(
                FinTransaction.account_id == acct, FinTransaction.balance_paise.is_not(None)).order_by(FinTransaction.txn_date, FinTransaction.id)).all()
            if not rows:
                continue
            dates = [r[0] for r in rows]
            for i, pt in enumerate(points):
                k = bisect.bisect_right(dates, pt) - 1
                if k >= 0:
                    totals[i] += rows[k][1]
                    seen[i] = True
        vals = [t for t, ok in zip(totals, seen) if ok]
        return sum(vals) // len(vals) if vals else None

    # ------------------------------------------------------------------ assessment
    def assess(self, app_id: uuid.UUID, trigger: str = "on_demand") -> EligibilityAssessment:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            case, people = self._facts(s, app)
            inputs = E.facts_dict(case, people)
            h = hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()
            last = s.scalar(select(EligibilityAssessment).where(EligibilityAssessment.application_id == app.id)
                            .order_by(EligibilityAssessment.created_at.desc()).limit(1))
            if last is not None and last.inputs_hash == h:
                return last
            if last is not None and trigger == "on_demand":
                trigger = "policy.changed" if last.policy_version != EP.POLICY_VERSION else "inputs.changed"
            result = E.eligibility(case, people)
            row = EligibilityAssessment(application_id=app.id, inputs_hash=h, policy_version=EP.POLICY_VERSION, trigger=trigger,
                                        inputs=json.loads(json.dumps(inputs, default=str)), result=result)
            s.add(row)
            s.flush()
            return row

    def _authorise(self, p: Principal, app_id: uuid.UUID) -> None:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self._authorise(p, app_id)
        row = self.assess(app_id)
        return self.present(row, p)

    @staticmethod
    def present(row: EligibilityAssessment, p: Principal) -> dict[str, Any]:
        r = row.result
        base = {"assessment_id": str(row.id), "created_at": row.created_at.isoformat(), "trigger": row.trigger, "policy_version": row.policy_version,
                "outcome": r["outcome"], "requested": r["requested"], "eligible": r["eligible"], "offer": r["offer"],
                "emi_at_offer": r["emi_at_offer"], "rate_pa": r["rate_pa"], "tenure_months": r["tenure_months"], "binding_label": r["binding_label"]}
        if not p.is_staff:
            return base
        return {**base, **{k: r[k] for k in ("binding_constraint", "constraints", "household_income", "obligations", "obligation_lines", "foir_cap",
                                             "foir_at_offer", "max_emi", "emi_basis", "max_tenure_months", "ltv_cap", "applicants", "flags")},
                "property_value": r.get("property_value"), "property_basis": r.get("property_basis"),
                "inputs_hash": row.inputs_hash}

    def what_if(self, p: Principal, app_id: uuid.UUID, tenure: int | None, amount: int | None) -> dict[str, Any]:
        self._authorise(p, app_id)
        if tenure is not None and not 12 <= tenure <= 480:
            raise Unprocessable("Tenure must be 12–480 months.")
        with self.db.session() as s:
            app = s.get(Application, app_id)
            case, people = self._facts(s, app)
        if tenure:
            case.tenure = tenure
        if amount is not None:
            case.amount = amount
        r = E.eligibility(case, people)
        return {"outcome": r["outcome"], "eligible": r["eligible"], "offer": r["offer"], "emi_at_offer": r["emi_at_offer"],
                "tenure_months": r["tenure_months"], "binding_label": r["binding_label"], "foir_at_offer": r["foir_at_offer"]}

    def history(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        self._authorise(p, app_id)
        with self.db.session() as s:
            rows = s.scalars(select(EligibilityAssessment).where(EligibilityAssessment.application_id == app_id)
                             .order_by(EligibilityAssessment.created_at.desc()).limit(50)).all()
            return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "trigger": r.trigger, "outcome": r.result["outcome"],
                     "eligible": r.result["eligible"], "binding": r.result["binding_constraint"], "inputs_hash": r.inputs_hash[:12]} for r in rows]

    # ------------------------------------------------------------------ event-driven recompute (coalesced)
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty[app_id] = event["topic"]

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, {}
        for app_id, topic in dirty.items():
            try:
                self.assess(uuid.UUID(app_id), trigger=topic)
            except NotFound:
                pass
        return len(dirty)
