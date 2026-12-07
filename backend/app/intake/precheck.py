"""Instant indicative eligibility check (advisory only — never a credit decision).

Inputs are a handful of numbers, so the whole check is O(a + l) for a applicants and
l existing loans (both tiny), i.e. effectively O(1). All money is integer paise and all
arithmetic uses Decimal, so there are no floating-point rounding surprises.

The real eligibility (bank-statement income, bureau obligations, valuation) comes from
Features 4–6 and the decision from Feature 10.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from app.intake import policy as P
from app.intake.enums import (
    EARNING_TYPES,
    EmploymentType,
    ObligationType,
    PrecheckOutcome,
    Product,
    PropertyType,
)

_ONE = Decimal(1)


@dataclass(frozen=True, slots=True)
class ObligationInput:
    type: ObligationType
    emi_paise: int
    outstanding_paise: int
    months_remaining: int | None


@dataclass(frozen=True, slots=True)
class ApplicantInput:
    is_primary: bool
    age: int | None
    employment_type: EmploymentType | None
    net_monthly_income_paise: int
    other_monthly_income_paise: int
    retirement_age: int | None
    obligations: tuple[ObligationInput, ...] = ()


@dataclass(frozen=True, slots=True)
class PropertyInput:
    identified: bool
    property_type: PropertyType | None
    value_paise: int | None
    stamp_duty_paise: int | None


@dataclass(frozen=True, slots=True)
class PrecheckInput:
    product: Product
    amount_paise: int
    tenure_months: int
    applicants: tuple[ApplicantInput, ...]
    property: PropertyInput


@dataclass(slots=True)
class PrecheckResult:
    outcome: PrecheckOutcome
    reasons: list[dict[str, str]] = field(default_factory=list)
    indicative_rate_pa: str = ""
    indicative_emi_paise: int = 0
    household_income_paise: int = 0
    existing_obligations_paise: int = 0
    foir: str | None = None
    foir_cap: str | None = None
    ltv: str | None = None
    ltv_cap: str | None = None
    max_by_income_paise: int = 0
    max_by_ltv_paise: int | None = None
    max_eligible_paise: int = 0
    tenure_used_months: int = 0
    max_tenure_by_age_months: int | None = None
    policy_version: str = P.POLICY_VERSION
    disclaimer: str = (
        "Indicative only, based on the details you entered. The final decision follows document, "
        "credit bureau and property verification."
    )

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__slots__}


# ---- maths -------------------------------------------------------------------------------

def monthly_rate(rate_pa: Decimal) -> Decimal:
    return rate_pa / Decimal(1200)


def emi(principal_paise: int, rate_pa: Decimal, months: int) -> int:
    """EMI = P·r·(1+r)^n / ((1+r)^n − 1). Decimal ** int uses exponentiation by squaring."""
    if principal_paise <= 0 or months <= 0:
        return 0
    r = monthly_rate(rate_pa)
    if r == 0:
        return int((Decimal(principal_paise) / months).to_integral_value(ROUND_HALF_UP))
    growth = (_ONE + r) ** months
    value = Decimal(principal_paise) * r * growth / (growth - _ONE)
    return int(value.to_integral_value(ROUND_HALF_UP))


def principal_for_emi(emi_paise: int, rate_pa: Decimal, months: int) -> int:
    """Inverse of ``emi``: the loan a given EMI can service."""
    if emi_paise <= 0 or months <= 0:
        return 0
    r = monthly_rate(rate_pa)
    if r == 0:
        return emi_paise * months
    growth = (_ONE + r) ** months
    value = Decimal(emi_paise) * (growth - _ONE) / (r * growth)
    return int(value.to_integral_value(ROUND_DOWN))


def foir_cap_for(income_paise: int) -> Decimal:
    for upper, cap in P.FOIR_BANDS:
        if income_paise <= upper:
            return cap
    return P.FOIR_BANDS[-1][1]  # pragma: no cover


def obligation_emi(o: ObligationInput) -> int:
    if o.type == ObligationType.CREDIT_CARD:
        return int((Decimal(o.outstanding_paise) * P.CREDIT_CARD_NOTIONAL_EMI_RATE).to_integral_value(ROUND_HALF_UP))
    if o.months_remaining is not None and o.months_remaining <= P.IGNORE_OBLIGATION_IF_MONTHS_LEFT_AT_MOST:
        return 0
    return o.emi_paise


def ltv_base(prop: PropertyInput) -> int:
    value = prop.value_paise or 0
    if value <= P.STAMP_DUTY_INCLUSION_CEILING_PAISE:
        value += prop.stamp_duty_paise or 0  # RBI exception for houses up to ₹10 lakh
    return value


def max_loan_by_ltv(product: Product, prop: PropertyInput) -> tuple[int | None, Decimal | None]:
    """Largest loan the property supports, and the LTV cap that applies at that amount."""
    if not prop.identified or not prop.value_paise:
        return None, None
    base = Decimal(ltv_base(prop))
    if product == Product.HOME_LOAN:
        best, best_cap = 0, None
        for upper, cap in P.HOME_LOAN_LTV_TIERS:
            candidate = min(int((base * cap).to_integral_value(ROUND_DOWN)), upper)
            if candidate > best:
                best, best_cap = candidate, cap
        return best, best_cap
    # LAP — lender policy by property class
    if prop.property_type in P.LAP_INELIGIBLE_PROPERTY:
        return 0, Decimal(0)
    if prop.property_type in (PropertyType.COMMERCIAL_SHOP, PropertyType.COMMERCIAL_OFFICE):
        cap = P.LAP_LTV["COMMERCIAL"]
    elif prop.property_type == PropertyType.INDUSTRIAL:
        cap = P.LAP_LTV["INDUSTRIAL"]
    else:
        cap = P.LAP_LTV["RESIDENTIAL"]
    return int((base * cap).to_integral_value(ROUND_DOWN)), cap


def ltv_cap_for_amount(product: Product, amount_paise: int, prop: PropertyInput) -> Decimal | None:
    if product == Product.HOME_LOAN:
        for upper, cap in P.HOME_LOAN_LTV_TIERS:
            if amount_paise <= upper:
                return cap
    return max_loan_by_ltv(product, prop)[1]


def _pct(x: Decimal) -> str:
    return str((x * 100).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _rupees(paise: int) -> str:
    rupees = paise // P.RUPEE
    s = str(rupees)
    if len(s) <= 3:
        return f"₹{s}"
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail])  # Indian digit grouping: 12,34,567


# ---- main --------------------------------------------------------------------------------

def run_precheck(inp: PrecheckInput) -> PrecheckResult:
    limits = P.PRODUCT_LIMITS[inp.product]
    rate = limits.indicative_rate_pa
    res = PrecheckResult(outcome=PrecheckOutcome.LIKELY_ELIGIBLE, indicative_rate_pa=str(rate))
    reasons = res.reasons
    hard_fail = False
    review = False

    # 1. household income and obligations: O(a + l)
    income = Decimal(0)
    obligations = 0
    for a in inp.applicants:
        if a.employment_type in EARNING_TYPES:
            income += Decimal(a.net_monthly_income_paise) + Decimal(a.other_monthly_income_paise) * P.OTHER_INCOME_WEIGHT
        obligations += sum(obligation_emi(o) for o in a.obligations)
    income_paise = int(income.to_integral_value(ROUND_DOWN))
    res.household_income_paise = income_paise
    res.existing_obligations_paise = obligations

    if income_paise <= 0:
        reasons.append({"code": "NO_INCOME", "message": "No applicant has a monthly income entered, so the loan cannot be serviced."})
        res.outcome = PrecheckOutcome.LIKELY_INELIGIBLE
        return res

    # 2. tenure allowed by the primary applicant's age at loan maturity
    tenure = inp.tenure_months
    primary = next((a for a in inp.applicants if a.is_primary), None)
    if primary and primary.age is not None and primary.employment_type is not None:
        if primary.employment_type == EmploymentType.SALARIED:
            max_age = min(primary.retirement_age or P.DEFAULT_RETIREMENT_AGE, P.MAX_RETIREMENT_AGE)
        else:
            max_age = P.MAX_AGE_AT_MATURITY.get(primary.employment_type, P.DEFAULT_RETIREMENT_AGE)
        max_by_age = max(0, (max_age - primary.age) * 12)
        res.max_tenure_by_age_months = min(max_by_age, limits.max_tenure_months)
        if tenure > max_by_age:
            review = True
            tenure = max(res.max_tenure_by_age_months, 0)
            reasons.append({
                "code": "TENURE_BEYOND_AGE",
                "message": f"The loan would run past age {max_age}. The maximum tenure is about "
                           f"{max_by_age // 12} years, so eligibility below uses that tenure.",
            })
    res.tenure_used_months = tenure
    if tenure < limits.min_tenure_months:
        reasons.append({"code": "AGE_TOO_HIGH_FOR_TENURE", "message": "The applicant's age leaves too little time to repay this loan."})
        res.outcome = PrecheckOutcome.LIKELY_INELIGIBLE
        return res

    # 3. FOIR
    new_emi = emi(inp.amount_paise, rate, tenure)
    res.indicative_emi_paise = new_emi
    cap = foir_cap_for(income_paise)
    foir = Decimal(obligations + new_emi) / Decimal(income_paise)
    res.foir, res.foir_cap = _pct(foir), _pct(cap)
    max_emi = int((Decimal(income_paise) * cap).to_integral_value(ROUND_DOWN)) - obligations
    res.max_by_income_paise = principal_for_emi(max_emi, rate, tenure) if max_emi > 0 else 0
    if foir > cap:
        review = True
        reasons.append({
            "code": "FOIR_HIGH",
            "message": f"Total EMIs would be {res.foir}% of monthly income; the limit at this income is {res.foir_cap}%.",
        })

    # 4. LTV
    max_ltv, _ = max_loan_by_ltv(inp.product, inp.property)
    res.max_by_ltv_paise = max_ltv
    if inp.product == Product.LAP and inp.property.property_type in P.LAP_INELIGIBLE_PROPERTY:
        hard_fail = True
        reasons.append({"code": "LAP_PLOT", "message": "A vacant plot cannot be mortgaged for a Loan Against Property."})
    elif max_ltv is not None and inp.property.value_paise:
        ltv_cap = ltv_cap_for_amount(inp.product, inp.amount_paise, inp.property)
        ltv = Decimal(inp.amount_paise) / Decimal(ltv_base(inp.property))
        res.ltv, res.ltv_cap = _pct(ltv), _pct(ltv_cap) if ltv_cap is not None else None
        if ltv_cap is not None and ltv > ltv_cap:
            review = True
            basis = "RBI limit" if inp.product == Product.HOME_LOAN else "lender limit"
            reasons.append({
                "code": "LTV_HIGH",
                "message": f"The loan is {res.ltv}% of the property value; the {basis} for this amount is {res.ltv_cap}%.",
            })
    elif not inp.property.identified:
        reasons.append({
            "code": "PROPERTY_NOT_IDENTIFIED",
            "message": "No property chosen yet, so this estimate is based on income only. The property value will also limit the loan.",
        })

    # 5. combine
    caps = [res.max_by_income_paise] + ([max_ltv] if max_ltv is not None else [])
    res.max_eligible_paise = max(0, min(caps))
    if res.max_eligible_paise < inp.amount_paise:
        review = True
        reasons.append({
            "code": "AMOUNT_ABOVE_ESTIMATE",
            "message": f"Based on these details the indicative maximum loan is {_rupees(res.max_eligible_paise)}.",
        })
        if Decimal(res.max_eligible_paise) < Decimal(inp.amount_paise) * P.INELIGIBLE_IF_ELIGIBLE_BELOW_SHARE_OF_REQUEST:
            hard_fail = True

    if hard_fail:
        res.outcome = PrecheckOutcome.LIKELY_INELIGIBLE
    elif review:
        res.outcome = PrecheckOutcome.NEEDS_REVIEW
    else:
        reasons.append({"code": "WITHIN_LIMITS", "message": "Income, EMIs and property value are within the usual limits."})
    return res
