"""The fact schema rule authors write against, and its assembly from Features 1–8 (docs/09 §5).

Facts are a flat dict: one O(1) lookup per reference. Money is in whole rupees, rates in
percent, so rules read like policy ("loan.amount > 7500000", "eligibility.foir_pct > 55").
None means unknown (not yet available) and evaluates as UNKNOWN.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select

from app.connectors.models import CreditReport
from app.core.time import today_ist
from app.documents.enums import DocStatus
from app.documents.models import Document
from app.documents.service import DocumentService
from app.intake import validators as V
from app.intake.models import Application
from app.kyc.models import KycProfile
from app.property.models import Collateral, PropertyCheck, PropertyValuation

N, S, B = "number", "string", "bool"
SCHEMA: dict[str, tuple[str, str]] = {
    # Feature 1 — application
    "loan.product": (S, "HOME_LOAN, LAP, BALANCE_TRANSFER, …"),
    "loan.purpose": (S, "purpose code"),
    "loan.channel": (S, "ONLINE, BRANCH, DSA"),
    "loan.amount": (N, "requested amount, ₹"),
    "loan.tenure_months": (N, "requested tenure"),
    "property.type": (S, "APARTMENT, INDEPENDENT_HOUSE, PLOT, …"),
    "property.transaction_type": (S, "BUILDER_PURCHASE, RESALE, SELF_CONSTRUCTION, …"),
    "property.occupancy": (S, "READY, UNDER_CONSTRUCTION, …"),
    "property.declared_value": (N, "declared property value, ₹"),
    "applicant.age": (N, "primary applicant age, years"),
    "applicant.employment_type": (S, "SALARIED, SELF_EMPLOYED_PROFESSIONAL, SELF_EMPLOYED_BUSINESS, PENSIONER, NOT_EARNING"),
    "applicant.months_in_current_job": (N, "salaried: months with the current employer"),
    "applicant.total_experience_months": (N, "salaried: total work experience"),
    "applicant.business_vintage_months": (N, "self-employed: months in business"),
    "applicants.count": (N, "applicants on the case"),
    # Feature 2 — documents
    "documents.pending": (N, "checklist items not yet verified"),
    "documents.total": (N, "checklist items"),
    # Feature 3 — KYC
    "kyc.all_verified": (B, "every applicant's KYC is VERIFIED"),
    "kyc.worst_status": (S, "least advanced KYC status across applicants"),
    "kyc.screening": (S, "worst sanctions screening: CONFIRMED, POTENTIAL, FALSE_POSITIVE, CLEAR"),
    # Feature 4 — bureau (worst across applicants for delinquency)
    "bureau.hit": (B, "the primary applicant has a bureau record"),
    "bureau.score": (N, "primary applicant bureau score"),
    "bureau.max_dpd_12m": (N, "worst days past due in 12 months, any applicant"),
    "bureau.max_dpd_24m": (N, "worst days past due in 24 months, any applicant"),
    "bureau.written_off": (N, "written-off accounts, any applicant"),
    "bureau.settled": (N, "settled accounts, any applicant"),
    "bureau.enquiries_6m": (N, "primary applicant credit enquiries in 6 months"),
    "bureau.card_utilisation_pct": (N, "primary applicant card balances / limits, %"),
    # Feature 5 — eligibility
    "eligibility.outcome": (S, "ELIGIBLE, PARTIAL, NOT_ELIGIBLE"),
    "eligibility.eligible": (N, "maximum eligible loan, ₹"),
    "eligibility.offer": (N, "loan that can be offered, ₹"),
    "eligibility.foir_pct": (N, "repayments incl. this loan / income, %"),
    "eligibility.foir_cap_pct": (N, "FOIR cap for this income, %"),
    "eligibility.ltv_pct": (N, "requested loan / property value used, %"),
    "eligibility.ltv_cap_pct": (N, "RBI LTV ceiling for this loan, %"),
    "eligibility.income": (N, "assessed household monthly income, ₹"),
    "eligibility.income_confidence": (S, "evidence for the main earner: HIGH, MEDIUM, LOW, NONE"),
    "eligibility.bounces_6m": (N, "bounced payments in 6 months, all applicants"),
    # Feature 6 — property
    "property.valuation_stage": (S, "NOT_STARTED, IN_PROGRESS, DONE"),
    "property.collateral_status": (S, "PROVISIONAL, FINAL, REVIEW"),
    "property.collateral_value": (N, "value used for LTV, ₹"),
    "property.construction_stage_pct": (N, "construction progress from the valuer, %"),
    "property.check.rera": (S, "PASS, FLAG, FAIL, PENDING"),
    "property.check.title": (S, "PASS, FLAG, FAIL, PENDING"),
    "property.check.cersai": (S, "PASS, FLAG, FAIL, PENDING"),
    "property.check.circle": (S, "PASS, FLAG, FAIL, PENDING"),
    "property.check.inflation": (S, "PASS, FLAG, FAIL, PENDING"),
    "property.check.location": (S, "PASS, FLAG, FAIL, PENDING"),
    # Feature 7 — risk
    "risk.grade": (S, "A1, A2, B1, B2, C1, C2, D, E"),
    "risk.score": (N, "scorecard points"),
    "risk.pd_pct": (N, "probability of default, %"),
    "risk.lgd_pct": (N, "loss given default, %"),
    "risk.el_bps": (N, "expected loss, basis points of exposure"),
    # Feature 8 — fraud
    "fraud.band": (S, "LOW, MEDIUM, HIGH"),
    "fraud.score": (N, "0–100"),
    "fraud.review": (S, "NONE, OPEN, CLEARED, CONFIRMED, REOPENED"),
}
TYPES = {k: v[0] for k, v in SCHEMA.items()}
KYC_ORDER = ["NOT_STARTED", "IN_PROGRESS", "ACTION_NEEDED", "FAILED", "NEEDS_REVIEW", "VERIFIED"]  # least → most advanced
SCREEN_ORDER = ["CONFIRMED", "POTENTIAL", "FALSE_POSITIVE", "CLEAR"]  # worst first


def _rupees(paise: int | None) -> int | None:
    return None if paise is None else paise // 100


def _pct(x) -> float | None:
    return None if x is None else round(float(x), 2)


def gather(s, app: Application, eligibility: dict | None, eligibility_inputs: dict | None, risk: dict | None, fraud: dict | None,
           today: date | None = None) -> dict[str, Any]:
    """eligibility / risk / fraud: the latest snapshot results of Features 5, 7 and 8 (plus the eligibility inputs)."""
    today = today or today_ist()
    prop = app.property or {}
    applicants = list(app.applicants)
    primary = next((a for a in applicants if a.role == "PRIMARY"), applicants[0] if applicants else None)
    pers, emp = (primary.personal or {}, primary.employment or {}) if primary else ({}, {})
    dob = pers.get("date_of_birth")
    f: dict[str, Any] = {k: None for k in SCHEMA}
    f.update({
        "loan.product": app.product, "loan.purpose": app.purpose, "loan.channel": app.channel,
        "loan.amount": _rupees(app.amount_paise), "loan.tenure_months": app.tenure_months,
        "property.type": prop.get("property_type"), "property.transaction_type": prop.get("transaction_type"),
        "property.occupancy": prop.get("occupancy"), "property.declared_value": int(prop["value"]) // 100 if prop.get("value") else None,
        "applicant.age": V.age_on(date.fromisoformat(dob), today) if dob else None,
        "applicant.employment_type": emp.get("employment_type"), "applicant.months_in_current_job": emp.get("months_in_current_job"),
        "applicant.total_experience_months": emp.get("total_experience_months"), "applicant.business_vintage_months": emp.get("business_vintage_months"),
        "applicants.count": len(applicants),
    })

    # documents
    if app.checklist:
        docs = s.scalars(select(Document).where(Document.application_id == app.id, Document.status != DocStatus.DELETED.value)).all()
        by_item: dict[tuple, list] = {}
        for d in docs:
            by_item.setdefault((d.checklist_code, str(d.applicant_id) if d.applicant_id else None), []).append(d)
        statuses = [DocumentService._item_status(it["code"], by_item.get((it["code"], it["applicant_id"]), []))["status"] for it in app.checklist]
        f["documents.total"], f["documents.pending"] = len(statuses), sum(1 for x in statuses if x != "VERIFIED")

    # KYC
    profiles = {p.applicant_id: p for p in s.scalars(select(KycProfile).where(KycProfile.application_id == app.id))}
    sts = [(profiles[a.id].status if a.id in profiles else "NOT_STARTED") for a in applicants]
    if sts:
        f["kyc.all_verified"] = all(x == "VERIFIED" for x in sts)
        f["kyc.worst_status"] = min(sts, key=lambda x: KYC_ORDER.index(x) if x in KYC_ORDER else 0)
    screens = [p.screening for p in profiles.values() if p.screening]
    if screens:
        f["kyc.screening"] = min(screens, key=lambda x: SCREEN_ORDER.index(x) if x in SCREEN_ORDER else 0)

    # bureau
    worst12 = worst24 = wo = st = None
    for a in applicants:
        rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == a.id).order_by(CreditReport.pulled_at.desc()).limit(1))
        if rep is None:
            continue
        ft = rep.features or {}
        worst12 = max(worst12 or 0, int(ft.get("max_dpd_12m") or 0))
        worst24 = max(worst24 or 0, int(ft.get("max_dpd_24m") or 0))
        wo, st = (wo or 0) + int(ft.get("written_off") or 0), (st or 0) + int(ft.get("settled") or 0)
        if a is primary:
            f["bureau.hit"] = bool(rep.score)
            f["bureau.score"] = rep.score
            f["bureau.enquiries_6m"] = ft.get("enquiries_6m")
            f["bureau.card_utilisation_pct"] = _pct(ft["card_utilisation"] * 100) if ft.get("card_utilisation") is not None else None
    f.update({"bureau.max_dpd_12m": worst12, "bureau.max_dpd_24m": worst24, "bureau.written_off": wo, "bureau.settled": st})

    # eligibility
    if eligibility:
        e = eligibility
        people = e.get("applicants") or []
        earner = max(people, key=lambda p: p["assessed_income"], default=None)
        value = e.get("property_value")
        f.update({"eligibility.outcome": e["outcome"], "eligibility.eligible": _rupees(e["eligible"]), "eligibility.offer": _rupees(e["offer"]),
                  "eligibility.foir_pct": _pct(e.get("foir_at_offer")), "eligibility.foir_cap_pct": _pct(e.get("foir_cap")),
                  "eligibility.ltv_pct": round(100 * (app.amount_paise or 0) / value, 2) if value and app.amount_paise else None,
                  "eligibility.ltv_cap_pct": _pct(e.get("ltv_cap")), "eligibility.income": _rupees(e.get("household_income")),
                  "eligibility.income_confidence": earner["confidence"] if earner else None,
                  "eligibility.bounces_6m": sum(int(a.get("bounces_6m") or 0) for a in (eligibility_inputs or {}).get("applicants", []))})

    # property
    checks = {c.check: c.result for c in s.scalars(select(PropertyCheck).where(PropertyCheck.application_id == app.id))}
    col = s.get(Collateral, app.id)
    has_val = s.scalar(select(PropertyValuation.id).where(PropertyValuation.application_id == app.id).limit(1)) is not None
    f["property.valuation_stage"] = "NOT_STARTED" if not (has_val or checks) else ("DONE" if col is not None and col.status == "FINAL" else "IN_PROGRESS")
    if col is not None:
        f.update({"property.collateral_status": col.status, "property.collateral_value": _rupees(col.ltv_value_paise),
                  "property.construction_stage_pct": col.construction_stage_pct})
    for name in ("rera", "title", "cersai", "circle", "inflation", "location"):
        f[f"property.check.{name}"] = checks.get(name.upper())

    # risk and fraud
    if risk:
        f.update({"risk.grade": risk["grade"], "risk.score": risk["score"], "risk.pd_pct": round(risk["pd"] * 100, 3),
                  "risk.lgd_pct": float(risk["lgd"]["lgd"]), "risk.el_bps": risk["el_bps"]})
    if fraud:
        f.update({"fraud.band": fraud["band"], "fraud.score": fraud["score"], "fraud.review": fraud["review_status"]})
    return f

