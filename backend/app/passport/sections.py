"""Assemble passport sections from the exact snapshots a decision rested on (docs/12 §4).

Uses the evidence ids stored on the decision (Feature 10), never "the latest" rows, so the
passport describes the decision as it was taken. No raw PAN, mobile or account numbers.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select

from app.connectors.models import CreditReport
from app.decision.models import CreditDecision
from app.documents.enums import DocStatus
from app.documents.models import Document, DocumentFlag
from app.documents.service import DocumentService
from app.eligibility.service import EligibilityAssessment
from app.fraud.models import FraudAssessment, FraudReview
from app.intake.models import Application, StatusHistory
from app.kyc.models import KycProfile
from app.property.models import Collateral, PropertyCheck, PropertyValuation, Valuer
from app.risk.models import RiskAssessment, RiskModel
from app.rules.models import DeviationApproval, RuleEvaluation
from app.workbench.models import WorkEvent, WorkItem


def _get(s, model, ref: dict | None):
    return s.get(model, uuid.UUID(ref["id"])) if ref and ref.get("id") else None


def evidence_rows(s, dec: CreditDecision) -> dict[str, Any]:
    e = dec.evidence or {}
    return {"rules": _get(s, RuleEvaluation, e.get("rules")), "eligibility": _get(s, EligibilityAssessment, e.get("eligibility")),
            "risk": _get(s, RiskAssessment, e.get("risk")), "fraud": _get(s, FraudAssessment, e.get("fraud"))}


def build(s, app: Application, dec: CreditDecision) -> list[dict[str, Any]]:
    ev = evidence_rows(s, dec)
    rules, elig, risk, fraud = ev["rules"], ev["eligibility"], ev["risk"], ev["fraud"]
    facts = rules.facts if rules else {}
    applicants = list(app.applicants)
    secs: list[dict[str, Any]] = []

    def add(name: str, audience: str, data: dict[str, Any]) -> None:
        secs.append({"name": name, "audience": audience, "data": data})

    # ---------------------------------------------------------------- public
    add("public.application", "PUBLIC", {
        "case_no": app.case_no, "product": app.product, "purpose": app.purpose, "amount_requested": app.amount_paise, "tenure_months": app.tenure_months,
        "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
        "applicants": [{"name": a.full_name, "role": a.role} for a in applicants]})
    pub_dec: dict[str, Any] = {"outcome": dec.outcome, "decided_at": dec.created_at.isoformat()}
    if dec.outcome == "APPROVED":
        pub_dec.update({"amount": dec.amount_paise, "tenure_months": dec.tenure_months, "rate_pa": dec.rate_pa, "emi": dec.emi_paise,
                        "counter_offer": dec.counter_offer, "conditions": [c.get("message") or c.get("title") for c in dec.conditions]})
    else:
        pub_dec.update({"reasons": dec.borrower_reasons, "bureau_notice": dec.bureau_notice})
    add("public.decision", "PUBLIC", pub_dec)
    valued = s.scalar(select(func.count()).select_from(PropertyValuation).where(PropertyValuation.application_id == app.id,
                                                                                 PropertyValuation.status.in_(("DONE", "SUBMITTED"))))
    bureaus = sorted({r.bureau for a in applicants for r in s.scalars(select(CreditReport).where(CreditReport.applicant_id == a.id))})
    add("public.basis", "PUBLIC", {
        "checks": [c for c, ok in (
            ("Identity verified (KYC)", facts.get("kyc.all_verified") is True),
            ("Income assessed from verified sources", facts.get("eligibility.income_confidence") in ("HIGH", "MEDIUM")),
            ("Credit report obtained", bool(bureaus)),
            ("Property valued", bool(valued)),
            ("Verification checks completed", fraud is not None),
            ("Credit policy applied", rules is not None),
        ) if ok],
        "credit_bureaus": bureaus, "credit_policy": rules.rule_set if rules else None, "decided_by_channel": dec.channel,
        "versions": {"decision_policy": dec.policy_version, "rule_set": rules.rule_set if rules else None,
                     "eligibility_policy": elig.policy_version if elig else None, "risk_model": risk.model_version if risk else None}})

    # ---------------------------------------------------------------- staff
    profiles = {p.applicant_id: p for p in s.scalars(select(KycProfile).where(KycProfile.application_id == app.id))}
    add("staff.kyc", "STAFF", {"applicants": [{
        "name": a.full_name, "role": a.role, "status": profiles[a.id].status if a.id in profiles else "NOT_STARTED",
        "method": profiles[a.id].method if a.id in profiles else None, "screening": profiles[a.id].screening if a.id in profiles else None,
        "identity_confidence": profiles[a.id].identity_confidence if a.id in profiles else None,
        "aadhaar": f"XXXX XXXX {a.aadhaar_last4}" if a.aadhaar_last4 else None} for a in applicants]})

    docs = s.scalars(select(Document).where(Document.application_id == app.id, Document.status != DocStatus.DELETED.value)).all()
    by_item: dict[tuple, list] = {}
    for d in docs:
        by_item.setdefault((d.checklist_code, str(d.applicant_id) if d.applicant_id else None), []).append(d)
    flags = dict(s.execute(select(DocumentFlag.code, func.count()).where(DocumentFlag.document_id.in_([d.id for d in docs]))
                           .group_by(DocumentFlag.code)).all()) if docs else {}
    add("staff.documents", "STAFF", {
        "checklist": [{"code": it["code"], "label": it["label"], "status": DocumentService._item_status(it["code"], by_item.get((it["code"], it["applicant_id"]), []))["status"]}
                      for it in app.checklist or []],
        "documents": len(docs), "flags": flags,
        "files": [{"type": d.detected_type or d.checklist_code, "status": d.status, "sha256": d.upload_sha256} for d in docs]})

    if elig is not None:
        r = elig.result
        add("staff.eligibility", "STAFF", {"snapshot": {"id": str(elig.id), "hash": elig.inputs_hash, "policy": elig.policy_version, "trigger": elig.trigger},
                                           **{k: r.get(k) for k in ("outcome", "requested", "eligible", "offer", "binding_constraint", "constraints",
                                                                    "household_income", "obligations", "foir_cap", "foir_at_offer", "emi_at_offer", "rate_pa",
                                                                    "tenure_months", "ltv_cap", "property_value", "property_basis", "flags")},
                                           "applicants": [{k: p.get(k) for k in ("name", "role", "employment_type", "assessed_income", "confidence", "sources", "programme")}
                                                          for p in r.get("applicants", [])]})

    col = s.get(Collateral, app.id)
    vals = s.scalars(select(PropertyValuation).where(PropertyValuation.application_id == app.id).order_by(PropertyValuation.created_at)).all()
    valuers = {v.id: v for v in s.scalars(select(Valuer).where(Valuer.id.in_([x.valuer_id for x in vals if x.valuer_id])))}
    add("staff.property", "STAFF", {
        "collateral": {"status": col.status, "market_value": col.market_value_paise, "ltv_value": col.ltv_value_paise, "realisable": col.realisable_paise,
                       "distress": col.distress_paise, "basis": col.basis, "construction_stage_pct": col.construction_stage_pct} if col else None,
        "checks": [{"check": c.check, "result": c.result, "message": c.message} for c in s.scalars(select(PropertyCheck).where(PropertyCheck.application_id == app.id))],
        "valuations": [{"kind": v.kind, "status": v.status, "value": v.value_paise, "confidence": v.confidence, "round": v.round,
                        "valuer": valuers[v.valuer_id].name if v.valuer_id in valuers else None,
                        "independent": valuers[v.valuer_id].independent if v.valuer_id in valuers else None} for v in vals]})

    reports = []
    for a in applicants:
        rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id, CreditReport.pulled_at <= dec.created_at)
                       .order_by(CreditReport.pulled_at.desc()).limit(1))
        if rep is not None:
            f = rep.features or {}
            reports.append({"applicant": a.full_name, "bureau": rep.bureau, "score": rep.score, "control_number": rep.control_number,
                            "pulled_at": rep.pulled_at.isoformat(), **{k: f.get(k) for k in ("live_accounts", "max_dpd_12m", "max_dpd_24m", "written_off",
                                                                                              "settled", "enquiries_6m", "card_utilisation", "oldest_account_months")}})
    add("staff.bureau", "STAFF", {"reports": reports})

    if risk is not None:
        rr = risk.result
        model = s.get(RiskModel, risk.model_version)
        add("staff.risk", "STAFF", {"snapshot": {"id": str(risk.id), "hash": risk.inputs_hash, "model": risk.model_version},
                                    "grade": rr["grade"], "score": rr["score"], "pd": rr["pd"], "lgd": rr["lgd"], "ead": rr["ead"], "el": rr["el"],
                                    "el_bps": rr["el_bps"], "reasons": rr["reasons"],
                                    "lines": [{k: ln[k] for k in ("key", "label", "display", "bin_label", "points", "max_points")} for ln in rr["lines"]],
                                    "model_metrics": {k: model.artifact["metrics"][k] for k in ("auc", "gini", "ks", "brier")} if model else None})
    if fraud is not None:
        reviews = s.scalars(select(FraudReview).where(FraudReview.application_id == app.id, FraudReview.created_at <= dec.created_at)
                            .order_by(FraudReview.created_at)).all()
        add("staff.fraud", "STAFF", {"snapshot": {"id": str(fraud.id), "hash": fraud.inputs_hash, "policy": fraud.policy_version},
                                     "score": fraud.score, "band": fraud.band, "signals": fraud.signals,
                                     "linked_applications": fraud.graph.get("applications"),
                                     "reviews": [{"decision": r.decision, "note": r.note, "reviewer": r.reviewer, "at": r.created_at.isoformat()} for r in reviews]})
    if rules is not None:
        o = rules.outcome
        approvals = s.scalars(select(DeviationApproval).where(DeviationApproval.application_id == app.id, DeviationApproval.created_at <= dec.created_at)
                              .order_by(DeviationApproval.created_at)).all()
        add("staff.rules", "STAFF", {"snapshot": {"id": str(rules.id), "hash": rules.inputs_hash}, "rule_set": rules.rule_set,
                                     "rule_set_digest": o.get("rule_set_digest"), "result": rules.result, "facts": rules.facts,
                                     "trace": [{k: t.get(k) for k in ("code", "outcome", "authority", "status", "message", "missing", "approval", "basis")} for t in o["trace"]],
                                     "deviation_approvals": [{"rule": a.rule_code, "authority": a.authority, "by": a.approved_by, "role": a.role, "note": a.note,
                                                              "at": a.created_at.isoformat()} for a in approvals]})
    add("staff.decision", "STAFF", {"id": str(dec.id), "outcome": dec.outcome, "channel": dec.channel, "recommendation": dec.recommendation,
                                    "authority": dec.authority, "authority_level": dec.authority_level, "decided_by": dec.decided_by,
                                    "referral_notes": dec.referral_notes, "staff_reasons": dec.reasons, "terms": {
                                        "requested": dec.requested_paise, "amount": dec.amount_paise, "tenure_months": dec.tenure_months,
                                        "rate_pa": dec.rate_pa, "emi": dec.emi_paise, "counter_offer": dec.counter_offer},
                                    "evidence": dec.evidence, "policy_version": dec.policy_version})
    item = s.get(WorkItem, app.id)
    add("staff.timeline", "STAFF", {
        "status_history": [{"from": h.from_status, "to": h.to_status, "action": h.action, "actor": h.actor_id, "reason": h.reason, "at": h.created_at.isoformat()}
                           for h in s.scalars(select(StatusHistory).where(StatusHistory.application_id == app.id).order_by(StatusHistory.created_at))],
        "work": [{"kind": w.kind, "actor": w.actor, "detail": w.detail, "at": w.created_at.isoformat()}
                 for w in s.scalars(select(WorkEvent).where(WorkEvent.application_id == app.id, WorkEvent.created_at <= dec.created_at).order_by(WorkEvent.created_at))],
        "sla": {"due_at": item.sla_due_at.isoformat(), "paused_seconds": item.sla_paused_seconds} if item else None})
    return secs
