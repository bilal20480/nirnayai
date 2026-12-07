from decimal import Decimal

from app.intake import policy as P
from app.intake.enums import EmploymentType, ObligationType, PrecheckOutcome, Product, PropertyType
from app.intake.precheck import (
    ApplicantInput,
    ObligationInput,
    PrecheckInput,
    PropertyInput,
    emi,
    max_loan_by_ltv,
    principal_for_emi,
    run_precheck,
)

L = P.LAKH
R = P.RUPEE


def applicant(net=150_000, age=35, et=EmploymentType.SALARIED, obligations=(), primary=True, other=0):
    return ApplicantInput(is_primary=primary, age=age, employment_type=et, net_monthly_income_paise=net * R,
                          other_monthly_income_paise=other * R, retirement_age=None, obligations=tuple(obligations))


def prop(value=80 * L, ptype=PropertyType.APARTMENT, stamp=0, identified=True):
    return PropertyInput(identified=identified, property_type=ptype, value_paise=value, stamp_duty_paise=stamp)


class TestEmi:
    def test_textbook_value(self):
        # ₹50 lakh at 8.5% for 20 years ≈ ₹43,391
        assert emi(50 * L, Decimal("8.5"), 240) // R == 43_391

    def test_inverse(self):
        e = emi(50 * L, Decimal("8.5"), 240)
        assert abs(principal_for_emi(e, Decimal("8.5"), 240) - 50 * L) < 100 * R

    def test_zero_rate(self):
        assert emi(120 * R, Decimal(0), 12) == 10 * R


class TestLtv:
    def test_rbi_tiers(self):
        # ₹25 lakh house: 90% of 25L = 22.5L (<= 30L tier)
        assert max_loan_by_ltv(Product.HOME_LOAN, prop(25 * L))[0] == int(22.5 * L)
        # ₹50 lakh house: 90% = 45L but tier1 caps at 30L; 80% = 40L in tier2
        amount, cap = max_loan_by_ltv(Product.HOME_LOAN, prop(50 * L))
        assert amount == 40 * L and cap == Decimal("0.80")
        # ₹2 crore house: 75% = 1.5 Cr
        assert max_loan_by_ltv(Product.HOME_LOAN, prop(200 * L))[0] == 150 * L

    def test_stamp_duty_only_below_10_lakh(self):
        assert max_loan_by_ltv(Product.HOME_LOAN, prop(10 * L, stamp=L))[0] == int(9.9 * L)
        assert max_loan_by_ltv(Product.HOME_LOAN, prop(20 * L, stamp=L))[0] == 18 * L

    def test_lap_classes(self):
        assert max_loan_by_ltv(Product.LAP, prop(100 * L))[0] == 65 * L
        assert max_loan_by_ltv(Product.LAP, prop(100 * L, PropertyType.COMMERCIAL_SHOP))[0] == 55 * L
        assert max_loan_by_ltv(Product.LAP, prop(100 * L, PropertyType.PLOT))[0] == 0


class TestOutcome:
    def test_comfortable_case(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 50 * L, 240, (applicant(),), prop(80 * L)))
        assert r.outcome == PrecheckOutcome.LIKELY_ELIGIBLE
        assert r.ltv == "62.50" and r.ltv_cap == "80.00"

    def test_ltv_breach_needs_review(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 70 * L, 240, (applicant(net=300_000),), prop(80 * L)))
        assert r.outcome == PrecheckOutcome.NEEDS_REVIEW
        assert any(x["code"] == "LTV_HIGH" for x in r.reasons)

    def test_foir_breach(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 60 * L, 240, (applicant(net=60_000),), prop(100 * L)))
        assert any(x["code"] == "FOIR_HIGH" for x in r.reasons)
        assert r.outcome in (PrecheckOutcome.NEEDS_REVIEW, PrecheckOutcome.LIKELY_INELIGIBLE)

    def test_far_too_large_is_ineligible(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 200 * L, 240, (applicant(net=40_000),), prop(300 * L)))
        assert r.outcome == PrecheckOutcome.LIKELY_INELIGIBLE

    def test_obligations_reduce_capacity(self):
        free = run_precheck(PrecheckInput(Product.HOME_LOAN, 40 * L, 240, (applicant(),), prop()))
        loaded = run_precheck(PrecheckInput(Product.HOME_LOAN, 40 * L, 240, (applicant(obligations=[
            ObligationInput(ObligationType.PERSONAL_LOAN, 30_000 * R, 9 * L, 36)]),), prop()))
        assert loaded.max_by_income_paise < free.max_by_income_paise

    def test_loans_ending_soon_ignored_and_cards_notional(self):
        ending = ObligationInput(ObligationType.AUTO_LOAN, 20_000 * R, 50_000 * R, 3)
        card = ObligationInput(ObligationType.CREDIT_CARD, 0, 100_000 * R, None)
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 30 * L, 240, (applicant(obligations=[ending, card]),), prop()))
        assert r.existing_obligations_paise == 5_000 * R  # 5% of card outstanding only

    def test_tenure_capped_by_age(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 30 * L, 300, (applicant(age=45),), prop()))
        assert r.max_tenure_by_age_months == 180 and r.tenure_used_months == 180
        assert any(x["code"] == "TENURE_BEYOND_AGE" for x in r.reasons)

    def test_no_income(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 30 * L, 240, (applicant(et=EmploymentType.NOT_EARNING),), prop()))
        assert r.outcome == PrecheckOutcome.LIKELY_INELIGIBLE

    def test_co_applicant_income_adds(self):
        alone = run_precheck(PrecheckInput(Product.HOME_LOAN, 40 * L, 240, (applicant(net=50_000),), prop()))
        joint = run_precheck(PrecheckInput(Product.HOME_LOAN, 40 * L, 240,
                                           (applicant(net=50_000), applicant(net=50_000, primary=False)), prop()))
        assert joint.max_by_income_paise > alone.max_by_income_paise

    def test_unidentified_property_uses_income_only(self):
        r = run_precheck(PrecheckInput(Product.HOME_LOAN, 30 * L, 240, (applicant(),), prop(identified=False, value=None)))
        assert r.max_by_ltv_paise is None
        assert any(x["code"] == "PROPERTY_NOT_IDENTIFIED" for x in r.reasons)

    def test_lap_plot_rejected(self):
        r = run_precheck(PrecheckInput(Product.LAP, 30 * L, 120, (applicant(),), prop(100 * L, PropertyType.PLOT)))
        assert r.outcome == PrecheckOutcome.LIKELY_INELIGIBLE
