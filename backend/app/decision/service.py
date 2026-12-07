"""Credit decisions: recommendation from the latest evidence, delegated authority, stale-view guard,
committee dual control, risk-based terms, borrower-safe reasons, straight-through approval (docs/10).
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

from sqlalchemy import select

from app.connectors.models import CreditReport
from app.core.auth import Principal, Role
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.decision import engine as DE
from app.decision import policy as DP
from app.decision.models import CreditDecision, DecisionSignoff
from app.events.outbox import emit
from app.fraud.models import FraudAssessment
from app.intake.models import Application
from app.intake.service import IntakeService
from app.risk.models import RiskAssessment
from app.rules.models import RuleEvaluation
from app.rules.service import RulesService
from app.eligibility.service import EligibilityAssessment

DECIDABLE = ("SUBMITTED", "IN_PROCESSING")
SYSTEM = Principal(user_id="system", role=Role.ADMIN)  # STP actor; recorded as channel STP


class DecisionService:
    def __init__(self, db: Database, rules: RulesService, intake: IntakeService, stp_enabled: bool = True) -> None:
        self.db, self.rules, self.intake, self.stp_enabled = db, rules, intake, stp_enabled
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ evidence
    def _evidence(self, app_id: uuid.UUID) -> tuple[RuleEvaluation, dict[str, Any], dict[str, Any]]:
        """The rules evaluation (fresh, hash-cached) plus the snapshots it rested on."""
        ev = self.rules.evaluate(app_id)
        with self.db.session() as s:
            def latest(model):
                return s.scalar(select(model).where(model.application_id == app_id).order_by(model.created_at.desc()).limit(1))
            er, rk, fa = latest(EligibilityAssessment), latest(RiskAssessment), latest(FraudAssessment)
            evidence = {
                "rules": {"id": str(ev.id), "hash": ev.inputs_hash, "rule_set": ev.rule_set, "result": ev.result},
                "eligibility": {"id": str(er.id), "hash": er.inputs_hash, "policy": er.policy_version} if er else None,
                "risk": {"id": str(rk.id), "hash": rk.inputs_hash, "model": rk.model_version, "grade": rk.grade, "pd": rk.pd} if rk else None,
                "fraud": {"id": str(fa.id), "hash": fa.inputs_hash, "policy": fa.policy_version, "band": fa.band, "score": fa.score} if fa else None,
                "decision_policy": DP.POLICY_VERSION,
            }
            ctx = {"elig": er.result if er else {}, "risk": rk.result if rk else {}}
        return ev, evidence, ctx

    # ------------------------------------------------------------------ views
    def view(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")
            status = app.status
            dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app_id))
            dec_view = self._decision_view(dec, p.is_staff) if dec else None
        if not p.is_staff:
            return {"status": status, "decision": dec_view}
        out: dict[str, Any] = {"status": status, "decision": dec_view, "policy_version": DP.POLICY_VERSION}
        if dec is None and status in DECIDABLE:
            ev, evidence, ctx = self._evidence(app_id)
            rec = DE.recommend(ev.outcome, ev.facts, ctx["elig"])
            with self.db.session() as s:
                sign = s.scalar(select(DecisionSignoff).where(DecisionSignoff.application_id == app_id, DecisionSignoff.evaluation_id == ev.id)
                                .order_by(DecisionSignoff.created_at).limit(1))
            level = DP.ROLE_LEVEL.get(p.role.value, 0)
            out.update({"evaluation_id": str(ev.id), "evaluated_at": ev.created_at.isoformat(), "rules_result": ev.result, **rec,
                        "your_level": level, "you_can_approve": rec["can_approve"] and level >= min(rec["required_level"], 3),
                        "you_can_decline": level >= 1, "evidence": evidence,
                        "first_signature": {"by": sign.signed_by, "role": sign.role, "at": sign.created_at.isoformat(), "note": sign.note} if sign else None})
        return out

    @staticmethod
    def _decision_view(d: CreditDecision, staff: bool) -> dict[str, Any]:
        base = {"outcome": d.outcome, "decided_at": d.created_at.isoformat()}
        if d.outcome == "APPROVED":
            base.update({"amount": d.amount_paise, "requested": d.requested_paise, "tenure_months": d.tenure_months, "rate_pa": d.rate_pa,
                         "emi": d.emi_paise, "counter_offer": d.counter_offer, "conditions": [c["message"] or c["title"] for c in d.conditions]})
        else:
            base.update({"reasons": d.borrower_reasons, "bureau_notice": d.bureau_notice})
        if staff:
            base.update({"id": str(d.id), "channel": d.channel, "recommendation": d.recommendation, "authority": d.authority,
                         "authority_level": d.authority_level, "decided_by": d.decided_by, "staff_reasons": d.reasons,
                         "referral_notes": d.referral_notes, "evidence": d.evidence, "policy_version": d.policy_version,
                         "conditions_detail": d.conditions})
        return base

    # ------------------------------------------------------------------ decide
    def _load_for_decision(self, p: Principal, app_id: uuid.UUID, evaluation_id: uuid.UUID | None):
        if not p.is_staff:
            raise Forbidden("Only credit staff can decide applications.")
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            if s.scalar(select(CreditDecision.id).where(CreditDecision.application_id == app_id)) is not None:
                raise Conflict("This application has already been decided.")
            if app.status not in DECIDABLE:
                raise Conflict(f"An application that is {app.status.replace('_', ' ').lower()} cannot be decided.")
        ev, evidence, ctx = self._evidence(app_id)
        if evaluation_id is not None and ev.id != evaluation_id:
            raise Conflict("The case changed since you opened it (new data or rules). Review the latest evaluation and decide again.",
                           extra={"evaluation_id": str(ev.id)})
        return ev, evidence, ctx

    def approve(self, p: Principal, app_id: uuid.UUID, evaluation_id: uuid.UUID | None, note: str, referral_notes: dict[str, str] | None = None,
                *, channel: str = "MANUAL") -> dict[str, Any]:
        ev, evidence, ctx = self._load_for_decision(p, app_id, evaluation_id)
        rec = DE.recommend(ev.outcome, ev.facts, ctx["elig"])
        if not rec["can_approve"]:
            raise Conflict(f"This case cannot be approved: {rec['why']}")
        level = DP.ROLE_LEVEL.get(p.role.value, 0)
        need = rec["required_level"]
        if level < min(need, 3):
            raise Forbidden(f"Approval needs {rec['required_authority'].replace('_', ' ').lower()} authority.")
        referral_notes = {k: v.strip() for k, v in (referral_notes or {}).items() if v and v.strip()}
        if channel == "MANUAL":
            if len((note or "").strip()) < DP.NOTE_MIN:
                raise Unprocessable(f"Record the sanction note (at least {DP.NOTE_MIN} characters).")
            missing = [r["code"] for r in rec["referrals"] if len(referral_notes.get(r["code"], "")) < DP.NOTE_MIN]
            if missing:
                raise Unprocessable("Record an observation for each referral.", errors=[{"field": f"referral_notes.{c}", "message": "Write what was checked."} for c in missing])
        now = utcnow()
        signer = {"by": p.user_id, "role": p.role.value, "at": now.isoformat(), "note": (note or "").strip()[:1000]}
        with self.db.session() as s:
            app = s.get(Application, app_id)
            signers = [signer]
            if need == DP.COMMITTEE_LEVEL:
                first = s.scalar(select(DecisionSignoff).where(DecisionSignoff.application_id == app_id, DecisionSignoff.evaluation_id == ev.id)
                                 .order_by(DecisionSignoff.created_at).limit(1))
                if first is None:
                    s.add(DecisionSignoff(application_id=app_id, evaluation_id=ev.id, signed_by=p.user_id, role=p.role.value, note=signer["note"],
                                          referral_notes=referral_notes))
                    emit(s, "decision.first_signature", app_id, {"application_id": str(app_id), "by": p.user_id})
                    return {"status": app.status, "awaiting": "SECOND_SIGNATURE", "first_signature": signer}
                if first.signed_by == p.user_id:
                    raise Conflict("A committee case needs a second, different approver.")
                signers = [{"by": first.signed_by, "role": first.role, "at": first.created_at.isoformat(), "note": first.note}, signer]
                referral_notes = {**first.referral_notes, **referral_notes}
            t = rec["terms"]
            dec = CreditDecision(application_id=app_id, outcome="APPROVED", channel=channel, recommendation=rec["recommendation"], requested_paise=t["requested"],
                                 amount_paise=t["amount"], tenure_months=t["tenure_months"], rate_pa=t["rate_pa"], emi_paise=t["emi"],
                                 counter_offer=t["counter_offer"], conditions=rec["conditions"], reasons=[], borrower_reasons=[], bureau_notice=None,
                                 authority_level=need, authority=rec["required_authority"], decided_by=signers, referral_notes=referral_notes,
                                 evidence={**evidence, "terms": t}, policy_version=DP.POLICY_VERSION)
            s.add(dec)
            self.intake._transition(s, app, "approve", p, f"{channel.lower()} approval")
            emit(s, "decision.approved", app_id, {"application_id": str(app_id), "amount": t["amount"], "rate_pa": t["rate_pa"],
                                                  "counter_offer": t["counter_offer"], "channel": channel})
            s.flush()
            return {"status": app.status, "decision": self._decision_view(dec, True)}

    def decline(self, p: Principal, app_id: uuid.UUID, evaluation_id: uuid.UUID | None, note: str) -> dict[str, Any]:
        ev, evidence, ctx = self._load_for_decision(p, app_id, evaluation_id)
        if len((note or "").strip()) < DP.DECLINE_NOTE_MIN:
            raise Unprocessable(f"Record why the application is declined (at least {DP.DECLINE_NOTE_MIN} characters).")
        rec = DE.recommend(ev.outcome, ev.facts, ctx["elig"])
        if rec["recommendation"] == "INCOMPLETE" and not rec["knockouts"]:
            raise Conflict("Information the policy needs is still missing; a decline must rest on complete facts or a knock-out.")
        risk_reasons = (ctx["risk"] or {}).get("reasons", [])
        reasons, bureau_based = DE.borrower_reasons(rec["knockouts"], risk_reasons, ev.facts.get("risk.grade"))
        with self.db.session() as s:
            app = s.get(Application, app_id)
            notice = None
            if bureau_based:
                bureaus = sorted({r.bureau for a in app.applicants for r in s.scalars(select(CreditReport).where(CreditReport.applicant_id == a.id))})
                notice = {"bureaus": bureaus, "text": f"This decision relied in part on information from {', '.join(bureaus) or 'a credit bureau'}. "
                                                      "You can get a free copy of your credit report from the bureau once a year and ask it to correct any error."}
            dec = CreditDecision(application_id=app_id, outcome="DECLINED", channel="MANUAL", recommendation=rec["recommendation"],
                                 requested_paise=rec["terms"]["requested"], conditions=[], reasons=rec["knockouts"] + [{"code": "OFFICER_NOTE", "message": note.strip()}],
                                 borrower_reasons=reasons, bureau_notice=notice, authority_level=1, authority="UNDERWRITER",
                                 decided_by=[{"by": p.user_id, "role": p.role.value, "at": utcnow().isoformat(), "note": note.strip()[:1000]}],
                                 referral_notes={}, evidence=evidence, policy_version=DP.POLICY_VERSION)
            s.add(dec)
            self.intake._transition(s, app, "decline", p, "credit decline")
            emit(s, "decision.declined", app_id, {"application_id": str(app_id), "knockouts": [k["code"] for k in rec["knockouts"]]})
            s.flush()
            return {"status": app.status, "decision": self._decision_view(dec, True)}

    # ------------------------------------------------------------------ straight-through processing
    def on_event(self, event: dict[str, Any]) -> None:
        if not self.stp_enabled:
            return
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id and (event.get("payload") or {}).get("result") == "APPROVE":
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        n = 0
        for app_id in dirty:
            try:
                ev, _evidence, ctx = self._evidence(uuid.UUID(app_id))
                rec = DE.recommend(ev.outcome, ev.facts, ctx["elig"])
                if rec["stp_eligible"]:
                    self.approve(SYSTEM, uuid.UUID(app_id), ev.id, "Straight-through approval within the STP mandate.", channel="STP")
                    n += 1
            except (NotFound, Conflict, Forbidden, Unprocessable):
                pass
        return n
