"""Pure eligibility calculation (no I/O). O(applicants × months) with closed-form EMI maths.

Every number in the result carries a ``basis`` string so the underwriter (and the Decision
Passport) can see where it came from.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from decimal import ROUND_DOWN, Decimal

from app.eligibility import policy as EP
from app.intake import policy as IP
from app.intake.enums import EmploymentType, Product, PropertyType
from app.intake.precheck import PropertyInput, emi, foir_cap_for, max_loan_by_ltv, principal_for_emi

SALARIED = {EmploymentType.SALARIED.value, EmploymentType.PENSIONER.value}
SELF_EMPLOYED = {EmploymentType.SELF_EMPLOYED_BUSINESS.value, EmploymentType.SELF_EMPLOYED_PROFESSIONAL.value}


@dataclass
class ApplicantFacts:
    applicant_id: str
    name: str
    role: str
    employment_type: str | None
    age: int | None
    retirement_age: int | None
    declared_net: int = 0                      # paise / month
    declared_obligations: list[dict] = field(default_factory=list)  # {type, lender, emi, outstanding, months_remaining}
    slips_net: list[int] = field(default_factory=list)              # verified salary slips, paise
    ais_annual: int | None = None                                   # latest AY salary paid (gross), paise
    bank_salary: list[int] = field(default_factory=list)            # salary credits per complete month, oldest→newest
    bank_months: int = 0
    bounces_6m: int = 0
    abb: int | None = None                                          # average bank balance, paise
    itr_incomes: list[tuple[str, int]] = field(default_factory=list)  # (AY, annual gross total income paise)
    gst_turnover_12m: int | None = None
    bureau: dict | None = None                                      # {total_emi, card_balance, live_lenders:[...]} paise


@dataclass
class CaseFacts:
    product: str
    amount: int
    tenure: int
    property_identified: bool
    property_type: str | None
    property_value: int | None
    stamp_duty: int | None
    property_basis: str = "declared by the applicant"


def rs(paise: int) -> str:
    """₹ with Indian digit grouping, whole rupees: 15000000 → ₹1,50,000."""
    digits = str(abs(paise) // 100)
    head, groups = digits[:-3], [digits[-3:]]
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ("-" if paise < 0 else "") + "₹" + ",".join(groups)


def _r(x: Decimal) -> int:
    return int(x.to_integral_value(ROUND_DOWN))


def assess_applicant(f: ApplicantFacts) -> dict:
    """Assessed monthly income (paise) for one applicant, with sources, confidence and flags."""
    out: dict = {"applicant_id": f.applicant_id, "name": f.name, "role": f.role, "employment_type": f.employment_type,
                 "assessed_income": 0, "confidence": "NONE", "sources": [], "flags": [], "programme": None, "abb_emi_capacity": None}
    src, flags = out["sources"], out["flags"]
    et = f.employment_type
    if et is None or et == EmploymentType.NOT_EARNING.value:
        out["programme"] = "NOT_EARNING"
        return out
    if et in SALARIED:
        salary = [m for m in f.bank_salary[-EP.SALARY_WINDOW_MONTHS:]]
        paid = [m for m in salary if m > 0]
        verified = None
        if len(paid) >= EP.MIN_SALARY_MONTHS:
            base = int(statistics.median(paid))
            variable = sum(max(0, m - base) for m in paid) / len(paid)
            verified = base + _r(Decimal(variable) * EP.VARIABLE_PAY_WEIGHT)
            src.append({"source": "BANK_SALARY_CREDITS", "monthly": verified,
                        "basis": f"median of {len(paid)} monthly salary credits = {rs(base)}, plus 50% of variable pay above it"})
            gaps = len(salary) - len(paid)
            if gaps:
                flags.append({"code": "SALARY_GAP", "message": f"No salary credit in {gaps} of the last {len(salary)} months."})
        slips = None
        if f.slips_net:
            slips = int(statistics.mean(f.slips_net))
            src.append({"source": "SALARY_SLIPS", "monthly": slips, "basis": f"average of {len(f.slips_net)} verified salary slips"})
        if f.ais_annual:
            src.append({"source": "AIS_26AS", "monthly": f.ais_annual // 12, "basis": "annual salary paid per AIS / 26AS ÷ 12 (gross)"})
        if f.declared_net:
            src.append({"source": "DECLARED", "monthly": f.declared_net, "basis": "take-home income stated in the application"})
        best = verified if verified is not None else slips
        if best is None:
            out["assessed_income"], out["confidence"] = f.declared_net, "LOW"
            flags.append({"code": "INCOME_UNVERIFIED", "message": "Income is not yet verified from bank statements or salary slips."})
        else:
            assessed = min(best, f.declared_net) if f.declared_net else best
            out["assessed_income"] = assessed
            agree = [s for s in (slips, verified) if s is not None]
            close = len(agree) == 2 and abs(agree[0] - agree[1]) <= Decimal(max(agree)) * EP.INCOME_TOLERANCE
            out["confidence"] = "HIGH" if (verified is not None and (close or slips is None)) else "MEDIUM"
            if f.declared_net and best < Decimal(f.declared_net) * (1 - EP.INCOME_TOLERANCE):
                flags.append({"code": "INCOME_SHORTFALL",
                              "message": f"Verified income ({rs(best)}) is more than 10% below the declared income ({rs(f.declared_net)})."})
        out["programme"] = "SALARY"
    elif et in SELF_EMPLOYED:
        programmes = []
        if f.itr_incomes:
            ys = sorted(f.itr_incomes)[-2:]
            annual = ys[-1][1] if (len(ys) == 2 and ys[-1][1] < ys[0][1]) else sum(v for _, v in ys) // len(ys)
            basis = (f"latest year ({ys[-1][0]}) used because it is lower" if len(ys) == 2 and ys[-1][1] < ys[0][1]
                     else f"average of {len(ys)} ITR year(s)")
            programmes.append(("ITR", annual // 12, basis))
        if f.gst_turnover_12m:
            m = _r(Decimal(f.gst_turnover_12m) * EP.GST_MARGIN / 12)
            programmes.append(("GST_SURROGATE", m, f"12-month GSTR-3B turnover × {EP.GST_MARGIN * 100:.0f}% margin ÷ 12"))
        for name, monthly, basis in programmes:
            src.append({"source": name, "monthly": monthly, "basis": basis})
        if f.abb:
            cap = _r(Decimal(f.abb) / EP.ABB_TO_EMI)
            out["abb_emi_capacity"] = cap
            src.append({"source": "BANKING_ABB", "monthly": None, "emi_capacity": cap,
                        "basis": f"average bank balance {rs(f.abb)} ÷ {EP.ABB_TO_EMI} = maximum total EMI"})
        if f.declared_net:
            src.append({"source": "DECLARED", "monthly": f.declared_net, "basis": "income stated in the application"})
        if programmes:
            name, monthly, _ = max(programmes, key=lambda p: p[1])
            out["assessed_income"], out["programme"] = monthly, name
            out["confidence"] = "HIGH" if name == "ITR" else "MEDIUM"
        elif f.abb:
            out["programme"], out["confidence"] = "BANKING_ABB", "MEDIUM"
        else:
            out["assessed_income"], out["confidence"], out["programme"] = f.declared_net, "LOW", "DECLARED"
            flags.append({"code": "INCOME_UNVERIFIED", "message": "Business income is not yet verified (ITR, GST or bank statements)."})
    if f.bounces_6m:
        flags.append({"code": "BOUNCES", "message": f"{f.bounces_6m} bounced payment(s) in the last 6 months."})
    return out


def obligations(applicants: list[ApplicantFacts]) -> tuple[int, list[dict]]:
    """Bureau EMIs (cards at 5 %) when a report exists; declared loans not in the bureau are added."""
    total, lines = 0, []
    for f in applicants:
        live = {l.lower() for l in (f.bureau or {}).get("live_lenders", [])}
        if f.bureau:
            card = _r(Decimal(f.bureau.get("card_balance", 0)) * IP.CREDIT_CARD_NOTIONAL_EMI_RATE)
            e = f.bureau.get("total_emi", 0)
            total += e + card
            lines.append({"applicant": f.name, "source": "BUREAU", "emi": e, "card_notional": card})
        for o in f.declared_obligations:
            if f.bureau and (o.get("lender") or "").lower() in live:
                continue
            months_left = o.get("months_remaining")
            if o.get("type") == "CREDIT_CARD":
                if f.bureau:
                    continue
                e = _r(Decimal(o.get("outstanding") or 0) * IP.CREDIT_CARD_NOTIONAL_EMI_RATE)
            elif months_left is not None and months_left <= IP.IGNORE_OBLIGATION_IF_MONTHS_LEFT_AT_MOST:
                continue
            else:
                e = o.get("emi") or 0
            total += e
            lines.append({"applicant": f.name, "source": "DECLARED", "lender": o.get("lender"), "emi": e})
    return total, lines


def eligibility(case: CaseFacts, applicants: list[ApplicantFacts]) -> dict:
    product = Product(case.product)
    limits = IP.PRODUCT_LIMITS[product]
    rate = limits.indicative_rate_pa
    people = [assess_applicant(f) for f in applicants]
    income = sum(p["assessed_income"] for p in people)
    obl, obl_lines = obligations(applicants)
    primary = next((f for f in applicants if f.role == "PRIMARY"), applicants[0] if applicants else None)
    flags = [dict(fl, applicant=p["name"]) for p in people for fl in p["flags"]]

    # tenure capped by the primary applicant's age at maturity (Feature 1 rule)
    tenure = case.tenure or limits.max_tenure_months
    max_tenure = limits.max_tenure_months
    if primary and primary.age is not None:
        if primary.employment_type == EmploymentType.SALARIED.value:
            max_age = min(primary.retirement_age or IP.DEFAULT_RETIREMENT_AGE, IP.MAX_RETIREMENT_AGE)
        else:
            max_age = IP.MAX_AGE_AT_MATURITY.get(EmploymentType(primary.employment_type), IP.DEFAULT_RETIREMENT_AGE) if primary.employment_type else 60
        max_tenure = max(0, min(limits.max_tenure_months, (max_age - primary.age) * 12))
    if tenure > max_tenure:
        flags.append({"code": "TENURE_CAPPED", "message": f"Tenure reduced to {max_tenure // 12} years so the loan ends by the retirement age.", "applicant": primary.name if primary else ""})
        tenure = max_tenure

    cap = foir_cap_for(income)
    if primary and primary.employment_type in SELF_EMPLOYED:
        cap -= EP.SELF_EMPLOYED_FOIR_HAIRCUT
    max_emi_income = max(0, _r(Decimal(income) * cap) - obl)
    abb_caps = [p["abb_emi_capacity"] for p in people if p.get("abb_emi_capacity")]
    max_emi_bank = max(0, max(abb_caps) - obl) if abb_caps else 0
    max_emi = max(max_emi_income, max_emi_bank)
    emi_basis = "banking (ABB) programme" if max_emi_bank > max_emi_income else f"FOIR {cap * 100:.0f}% of assessed income"

    constraints = {}
    constraints["INCOME"] = principal_for_emi(max_emi, rate, tenure) if tenure else 0
    ltv_amount, ltv_cap = max_loan_by_ltv(product, PropertyInput(case.property_identified,
                                                                  PropertyType(case.property_type) if case.property_type else None,
                                                                  case.property_value, case.stamp_duty))
    if ltv_amount is not None:
        constraints["LTV"] = ltv_amount
    if income:
        constraints["INCOME_MULTIPLE"] = income * EP.LOAN_TO_INCOME_MULTIPLE
    constraints["PRODUCT_MAX"] = limits.max_amount_paise
    binding = min(constraints, key=lambda k: constraints[k])
    eligible = max(0, constraints[binding])
    if eligible < limits.min_amount_paise:
        eligible = 0
    requested = case.amount or 0
    offer = min(requested, eligible) if requested else eligible
    new_emi = emi(offer, rate, tenure) if offer and tenure else 0
    foir_actual = (Decimal(obl + new_emi) / Decimal(income)) if income else None
    if not eligible:
        outcome = "NOT_ELIGIBLE"
    elif requested <= eligible:
        outcome = "ELIGIBLE"
    elif Decimal(eligible) >= Decimal(requested) * EP.PARTIAL_SHARE:
        outcome = "PARTIAL"
    else:
        outcome = "NOT_ELIGIBLE"
    labels = {"INCOME": "repayment capacity (FOIR)", "LTV": "property value (LTV limit)", "INCOME_MULTIPLE": f"{EP.LOAN_TO_INCOME_MULTIPLE}× monthly income",
              "PRODUCT_MAX": "product maximum"}
    return {
        "policy_version": EP.POLICY_VERSION, "outcome": outcome, "requested": requested, "eligible": eligible, "offer": offer,
        "binding_constraint": binding, "binding_label": labels[binding], "constraints": constraints,
        "household_income": income, "obligations": obl, "obligation_lines": obl_lines,
        "foir_cap": str((cap * 100).quantize(Decimal("0.1"))), "foir_at_offer": str((foir_actual * 100).quantize(Decimal("0.1"))) if foir_actual is not None else None,
        "max_emi": max_emi, "emi_basis": emi_basis, "emi_at_offer": new_emi, "rate_pa": str(rate), "tenure_months": tenure,
        "max_tenure_months": max_tenure, "ltv_cap": str(ltv_cap * 100) if ltv_cap is not None else None,
        "applicants": people, "flags": flags,
        "property_value": case.property_value, "property_basis": case.property_basis,
    }


def facts_dict(case: CaseFacts, applicants: list[ApplicantFacts]) -> dict:
    return {"case": asdict(case), "applicants": [asdict(a) for a in applicants], "policy": EP.POLICY_VERSION, "intake_policy": IP.POLICY_VERSION}
