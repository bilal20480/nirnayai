"""Pure decision logic: recommendation, delegated authority, pricing, STP, borrower reasons (docs/10)."""

from __future__ import annotations

import bisect
from decimal import Decimal
from typing import Any

from app.decision import policy as DP
from app.intake.precheck import emi
from app.rules.engine import AUTHORITY

_AMOUNT_CAPS = [m[2] for m in DP.MATRIX]
_GRADE_CAPS = [DP.GRADES.index(m[3]) for m in DP.MATRIX]


def matrix_level(amount_rupees: int, grade: str | None) -> int:
    """Smallest level allowed to sanction this amount and grade: two binary searches, O(log L).
    0 means no level may sanction it (beyond the product maximum or grade E)."""
    a = bisect.bisect_left(_AMOUNT_CAPS, amount_rupees)
    g = bisect.bisect_left(_GRADE_CAPS, DP.GRADES.index(grade)) if grade in DP.GRADES else len(DP.MATRIX) - 1
    i = max(a, g)
    return DP.MATRIX[i][0] if i < len(DP.MATRIX) else 0


def price(base_rate_pa: Decimal, grade: str | None) -> Decimal:
    return base_rate_pa + DP.SPREAD.get(grade or "", DP.SPREAD["D"])


def terms(facts: dict[str, Any], elig: dict[str, Any]) -> dict[str, Any]:
    requested = (facts.get("loan.amount") or 0) * 100
    offer = elig.get("offer") or 0
    amount = min(requested, offer) if offer else requested
    rate = price(Decimal(str(elig.get("rate_pa") or "8.75")), facts.get("risk.grade"))
    tenure = elig.get("tenure_months") or facts.get("loan.tenure_months") or 240
    return {"amount": amount, "requested": requested, "counter_offer": bool(offer) and offer < requested, "tenure_months": tenure,
            "rate_pa": str(rate), "base_rate_pa": str(elig.get("rate_pa")), "spread_pa": str(rate - Decimal(str(elig.get("rate_pa") or "8.75"))),
            "emi": emi(amount, rate, tenure) if amount and tenure else 0}


def recommend(rules: dict[str, Any], facts: dict[str, Any], elig: dict[str, Any]) -> dict[str, Any]:
    """rules: Feature 9 outcome; facts: its fact dict; elig: Feature 5 result."""
    result = rules["result"]
    referrals = rules.get("refers", [])
    blocking_refs = [r for r in referrals if r["category"] in DP.NOT_OVERRIDABLE]
    open_devs = [d for d in rules.get("deviations", []) if "approval" not in d]
    t = terms(facts, elig)
    grade = facts.get("risk.grade")
    amount_rupees = t["amount"] // 100
    m_level = matrix_level(amount_rupees, grade)
    # the sanctioning officer must be at least as senior as every deviation on the case (approved or not)
    dev_level = max((AUTHORITY[d["authority"]] for d in rules.get("deviations", [])), default=0)
    ref_level = DP.REFERRAL_OVERRIDE_LEVEL if referrals else 0
    level = max(m_level, dev_level, ref_level) if m_level else 0

    if result == "DECLINE":
        rec, why = "DECLINE", "A knock-out rule in the credit policy applies."
    elif result == "INCOMPLETE":
        rec, why = "INCOMPLETE", "Some information the policy needs is not available yet."
    elif open_devs:
        rec, why = "PENDING_DEVIATIONS", "Deviations must be approved before a decision."
    elif blocking_refs:
        rec, why = "REFER", "Fraud or compliance referrals must be resolved in their own review first."
    elif result == "REFER":
        rec, why = "REFER", "Referrals need a written observation from a credit manager or above."
    elif m_level == 0:
        rec, why = "DECLINE", "No delegated authority can sanction this amount at this risk grade."
    else:
        rec, why = "APPROVE", "Within the credit policy."
    can_approve = rec in ("APPROVE", "REFER") and not blocking_refs and level > 0
    stp = (result == "APPROVE" and not rules.get("deviations") and grade in DP.STP_GRADES and facts.get("fraud.band") == "LOW"
           and facts.get("eligibility.income_confidence") == "HIGH" and facts.get("property.collateral_status") == "FINAL"
           and amount_rupees <= DP.STP_MAX_AMOUNT and not t["counter_offer"])
    return {"recommendation": rec, "why": why, "terms": t, "can_approve": can_approve, "stp_eligible": stp,
            "required_level": level, "required_authority": DP.LEVEL_LABEL.get(level), "levels": {"matrix": m_level, "deviations": dev_level, "referrals": ref_level},
            "signatures_needed": DP.COMMITTEE_SIGNATURES if level == DP.COMMITTEE_LEVEL else 1,
            "referrals": [{"code": r["code"], "title": r["title"], "message": r.get("message"), "category": r["category"],
                           "overridable": r["category"] not in DP.NOT_OVERRIDABLE} for r in referrals],
            "knockouts": [{"code": k["code"], "title": k["title"], "message": k.get("message"), "category": k["category"]} for k in rules.get("knockouts", [])],
            "pending": [{"code": p["code"], "title": p["title"], "missing": p.get("missing", [])} for p in rules.get("pending", [])],
            "conditions": [{"code": c["code"], "title": c["title"], "message": c.get("message")} for c in rules.get("conditions", [])]}


def borrower_reasons(knockouts: list[dict], risk_reasons: list[dict], grade: str | None) -> tuple[list[str], bool]:
    """Plain reasons safe to give the borrower (FPC); staff-only detail replaced. Returns (reasons, bureau_based)."""
    out: list[str] = []
    bureau = False
    for k in knockouts:
        text = DP.BORROWER_TEXT.get(k["category"]) or k.get("message") or k["title"]
        if k["category"] in ("BUREAU", "RISK"):
            bureau = True
        if text not in out:
            out.append(text)
    if not out:  # judgement decline: explain with the scorecard's own reasons
        out.append("Our overall assessment of the application is outside our current lending policy.")
        for r in risk_reasons[:3]:
            out.append(r["message"] + ".")
            bureau = bureau or r["key"] in ("BUREAU_SCORE", "WORST_DPD_24M", "ENQUIRIES_6M", "CARD_UTILISATION", "CREDIT_VINTAGE")
    elif grade in ("D", "E") and any(k["category"] == "RISK" for k in knockouts):
        out.extend(r["message"] + "." for r in risk_reasons[:2])
    return out[:6], bureau
