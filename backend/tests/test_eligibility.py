"""Feature 5 — income assessment and eligibility."""

import random
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.connectors.models import FinAccount, FinTransaction
from app.eligibility import engine as E
from app.eligibility import policy as EP
from app.eligibility.service import EligibilityAssessment, EligibilityService
from app.intake.precheck import emi, principal_for_emi
from tests.conftest import Api, fill_complete
from tests.test_connectors import aa_flow, consent, post

L = 100_000  # ₹1,000 in paise
R = 100      # ₹1 in paise


def salaried(**kw) -> E.ApplicantFacts:
    base = dict(applicant_id="a1", name="Rahul", role="PRIMARY", employment_type="SALARIED", age=36, retirement_age=60,
                declared_net=150_000 * R)
    base.update(kw)
    return E.ApplicantFacts(**base)


def case(**kw) -> E.CaseFacts:
    base = dict(product="HOME_LOAN", amount=50_00_000 * R, tenure=240, property_identified=True, property_type="APARTMENT",
                property_value=80_00_000 * R, stamp_duty=5_60_000 * R)
    base.update(kw)
    return E.CaseFacts(**base)


# ---------------------------------------------------------------- salaried income
def test_median_ignores_one_off_bonus_and_counts_variable_at_half():
    months = [150_000 * R] * 5 + [450_000 * R]  # March bonus
    a = E.assess_applicant(salaried(bank_salary=months, declared_net=0))
    bank = next(s for s in a["sources"] if s["source"] == "BANK_SALARY_CREDITS")
    # median 1.5 L; variable = 3 L / 6 months = 50 k; 50 % of it = 25 k
    assert bank["monthly"] == 175_000 * R
    assert a["assessed_income"] == 175_000 * R and a["confidence"] == "HIGH" and a["programme"] == "SALARY"


def test_declared_caps_verified_and_slips_corroborate():
    a = E.assess_applicant(salaried(bank_salary=[160_000 * R] * 6, slips_net=[158_000 * R, 162_000 * R]))
    assert a["assessed_income"] == 150_000 * R  # lower of verified and declared
    assert a["confidence"] == "HIGH"
    assert {s["source"] for s in a["sources"]} == {"BANK_SALARY_CREDITS", "SALARY_SLIPS", "DECLARED"}


def test_slips_disagree_with_bank_is_medium():
    a = E.assess_applicant(salaried(bank_salary=[100_000 * R] * 6, slips_net=[150_000 * R]))
    assert a["confidence"] == "MEDIUM"


def test_income_shortfall_and_salary_gap_flags():
    a = E.assess_applicant(salaried(bank_salary=[100_000 * R, 0, 100_000 * R, 100_000 * R, 0, 100_000 * R]))
    codes = {f["code"] for f in a["flags"]}
    assert codes == {"SALARY_GAP", "INCOME_SHORTFALL"}
    assert a["assessed_income"] == 100_000 * R


def test_too_few_months_falls_back_to_slips_then_declared():
    a = E.assess_applicant(salaried(bank_salary=[150_000 * R] * 2, slips_net=[140_000 * R]))
    assert a["assessed_income"] == 140_000 * R and a["confidence"] == "MEDIUM"
    b = E.assess_applicant(salaried())
    assert b["assessed_income"] == 150_000 * R and b["confidence"] == "LOW"
    assert b["flags"][0]["code"] == "INCOME_UNVERIFIED"


def test_not_earning_contributes_nothing():
    a = E.assess_applicant(salaried(employment_type="NOT_EARNING"))
    assert a["assessed_income"] == 0 and a["programme"] == "NOT_EARNING"


def test_bounces_flagged():
    a = E.assess_applicant(salaried(bank_salary=[150_000 * R] * 6, bounces_6m=2))
    assert any(f["code"] == "BOUNCES" and "2 bounced" in f["message"] for f in a["flags"])


# ---------------------------------------------------------------- self-employed
def se(**kw):
    return salaried(**{"employment_type": "SELF_EMPLOYED_BUSINESS", "declared_net": 0, **kw})


def test_itr_average_of_two_years():
    a = E.assess_applicant(se(itr_incomes=[("2025-26", 24_00_000 * R), ("2024-25", 18_00_000 * R)]))
    assert a["programme"] == "ITR" and a["assessed_income"] == 21_00_000 * R // 12 and a["confidence"] == "HIGH"


def test_itr_lower_latest_year_used_alone():
    a = E.assess_applicant(se(itr_incomes=[("2024-25", 24_00_000 * R), ("2025-26", 12_00_000 * R)]))
    assert a["assessed_income"] == 12_00_000 * R // 12
    assert "latest year (2025-26)" in a["sources"][0]["basis"]


def test_best_programme_chosen_gst_vs_itr():
    a = E.assess_applicant(se(itr_incomes=[("2025-26", 6_00_000 * R)], gst_turnover_12m=2_40_00_000 * R))
    # GST: 2.4 Cr × 8 % / 12 = 1.6 L / month beats ITR 50 k / month
    assert a["programme"] == "GST_SURROGATE" and a["assessed_income"] == 160_000 * R and a["confidence"] == "MEDIUM"


def test_banking_abb_programme_sets_emi_capacity():
    a = E.assess_applicant(se(abb=3_00_000 * R))
    assert a["programme"] == "BANKING_ABB" and a["abb_emi_capacity"] == 200_000 * R
    r = E.eligibility(case(), [se(abb=3_00_000 * R)])
    assert r["max_emi"] == 200_000 * R and r["emi_basis"] == "banking (ABB) programme"


def test_self_employed_foir_haircut():
    f = se(itr_incomes=[("2025-26", 24_00_000 * R)])
    r = E.eligibility(case(), [f])
    # 2 L / month → band 65 % − 5 points = 60 %
    assert r["foir_cap"] == "60.0" and r["max_emi"] == 120_000 * R


# ---------------------------------------------------------------- obligations
def test_bureau_obligations_with_cards_and_declared_dedupe():
    f = salaried(bank_salary=[150_000 * R] * 6, declared_obligations=[
        {"type": "AUTO_LOAN", "lender": "HDFC Bank", "emi": 12_000 * R, "outstanding": 3_00_000 * R, "months_remaining": 30},
        {"type": "PERSONAL_LOAN", "lender": "Friend Finance", "emi": 5_000 * R, "outstanding": 50_000 * R, "months_remaining": 20},
        {"type": "PERSONAL_LOAN", "lender": "Ending Soon", "emi": 9_000 * R, "outstanding": 9_000 * R, "months_remaining": 1}],
        bureau={"total_emi": 12_000 * R, "card_balance": 40_000 * R, "live_lenders": ["HDFC Bank", "SBI Card"]})
    total, lines = E.obligations([f])
    # bureau 12 k + card 5 % of 40 k = 2 k; HDFC already in bureau; unknown lender 5 k added; ≤ 6 months left ignored
    assert total == 19_000 * R
    assert [(l["source"], l.get("lender")) for l in lines] == [("BUREAU", None), ("DECLARED", "Friend Finance")]


def test_declared_card_used_only_without_bureau():
    f = salaried(declared_obligations=[{"type": "CREDIT_CARD", "lender": "X", "emi": 0, "outstanding": 1_00_000 * R}])
    assert E.obligations([f])[0] == 5_000 * R
    f.bureau = {"total_emi": 0, "card_balance": 0, "live_lenders": []}
    assert E.obligations([f])[0] == 0


# ---------------------------------------------------------------- household, constraints and outcome
def test_co_applicant_income_is_clubbed():
    p = salaried(bank_salary=[100_000 * R] * 6, declared_net=0)
    c = salaried(applicant_id="a2", name="Priya", role="CO_APPLICANT", bank_salary=[60_000 * R] * 6, declared_net=0)
    r = E.eligibility(case(), [p, c])
    assert r["household_income"] == 160_000 * R and r["foir_cap"] == "65.0"


def test_binding_constraint_ltv():
    r = E.eligibility(case(amount=80_00_000 * R), [salaried(bank_salary=[400_000 * R] * 6, declared_net=0)])
    assert r["binding_constraint"] == "LTV" and r["binding_label"] == "property value (LTV limit)"
    assert r["eligible"] == r["constraints"]["LTV"] and r["outcome"] == "PARTIAL"


def test_binding_constraint_foir_and_offer_maths():
    # at 120 months the FOIR principal (~₹26 L) is below the 60× cap (₹36 L)
    r = E.eligibility(case(tenure=120), [salaried(bank_salary=[60_000 * R] * 6, declared_net=0)])
    assert r["binding_constraint"] == "INCOME"
    assert r["max_emi"] == 33_000 * R  # 55 % of 60 k
    assert r["eligible"] == principal_for_emi(33_000 * R, Decimal(r["rate_pa"]), 120)
    assert r["offer"] == r["eligible"] and r["emi_at_offer"] == emi(r["offer"], Decimal(r["rate_pa"]), 120)
    assert Decimal(r["foir_at_offer"]) <= Decimal("55.0")


def test_binding_constraint_income_multiple():
    # ABB lets a small ITR income carry a big EMI; the 60× multiple then binds
    f = se(abb=30_00_000 * R, itr_incomes=[("2025-26", 2_40_000 * R)])
    r = E.eligibility(case(amount=70_00_000 * R, property_value=5_00_00_000 * R), [f])
    assert r["binding_constraint"] == "INCOME_MULTIPLE" and r["eligible"] == 20_000 * R * 60


def test_tenure_capped_by_age():
    r = E.eligibility(case(tenure=300), [salaried(age=45, bank_salary=[150_000 * R] * 6)])
    assert r["tenure_months"] == 180 and any(f["code"] == "TENURE_CAPPED" for f in r["flags"])


def test_not_eligible_when_far_below_request():
    r = E.eligibility(case(), [salaried(bank_salary=[20_000 * R] * 6, declared_net=0)])
    assert r["outcome"] == "NOT_ELIGIBLE" and r["eligible"] < r["requested"] * EP.PARTIAL_SHARE


def test_no_income_is_not_eligible():
    r = E.eligibility(case(), [salaried(employment_type="NOT_EARNING")])
    assert r["eligible"] == 0 and r["outcome"] == "NOT_ELIGIBLE" and r["emi_at_offer"] == 0


# ---------------------------------------------------------------- ABB equals brute force
def _brute_abb(rows, months):
    vals = []
    for m in months:
        for d in EP.ABB_DAYS:
            pt = date(int(m[:4]), int(m[5:]), d)
            before = [b for (t, b) in rows if t <= pt]
            if before:
                vals.append(before[-1])
    return sum(vals) // len(vals) if vals else None


def test_abb_bisect_equals_brute_force(app, borrower):
    c = app.state.container
    a = borrower.create()
    fill_complete(borrower, a["id"])
    app_ = borrower.submit(a["id"]).json()
    rnd = random.Random(7)
    with c.db.session() as s:
        acct = FinAccount(application_id=uuid.UUID(app_["id"]), applicant_id=uuid.UUID(app_["applicants"][0]["id"]), account_hmac="x" * 64,
                          bank="Test", masked_number="XX1234", account_type="SAVINGS", sources=["AA"])
        s.add(acct)
        s.flush()
        day, bal, rows = date(2026, 1, 3), 50_000 * R, []
        while day < date(2026, 11, 30):
            delta = rnd.randint(-20_000, 25_000) * R
            bal += delta
            s.add(FinTransaction(account_id=acct.id, txn_key=f"{day}|{len(rows)}", txn_date=day, direction="CREDIT" if delta > 0 else "DEBIT",
                                 amount_paise=abs(delta), balance_paise=bal, narration="X", mode="OTHERS", source="AA"))
            rows.append((day, bal))
            day += timedelta(days=rnd.randint(1, 4))
        s.flush()
        months = [f"2026-{m:02d}" for m in range(1, 12)]
        assert EligibilityService._abb(s, [acct.id], months) == _brute_abb(rows, months)


# ---------------------------------------------------------------- service, API, snapshots, events
@pytest.fixture
def submitted(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    app_ = borrower.submit(a["id"]).json()
    return {"id": app_["id"], "aid": app_["applicants"][0]["id"]}


def elig(api: Api, case_):
    return api.c.get(f"/api/v1/applications/{case_['id']}/eligibility", headers=api.headers)


def test_declared_only_assessment_and_borrower_view(app, borrower, staff, submitted):
    r = elig(borrower, submitted)
    assert r.status_code == 200
    b = r.json()
    assert set(b) >= {"outcome", "eligible", "offer", "emi_at_offer", "binding_label"}
    assert "applicants" not in b and "flags" not in b and "inputs_hash" not in b  # breakdown is staff-only
    s = elig(staff, submitted).json()
    assert s["applicants"][0]["confidence"] == "LOW" and s["applicants"][0]["flags"][0]["code"] == "INCOME_UNVERIFIED"
    assert s["assessment_id"] == b["assessment_id"]  # same snapshot reused


def test_other_borrower_cannot_see(client, submitted):
    other = Api(client, "someone-else")
    assert elig(other, submitted).status_code == 404


def test_snapshot_reused_until_data_changes_then_event_recomputes(app, borrower, staff, submitted):
    c = app.state.container
    first = elig(staff, submitted).json()
    assert elig(staff, submitted).json()["assessment_id"] == first["assessment_id"]
    consent(borrower, submitted, "ACCOUNT_AGGREGATOR")
    aa_flow(app, borrower, submitted)
    post(borrower, f"/applicants/{submitted['aid']}/bureau/pull")
    c.relay.run_once()  # both events delivered in one batch → one recompute
    with c.db.session() as s:
        rows = s.scalars(select(EligibilityAssessment).where(EligibilityAssessment.application_id == uuid.UUID(submitted["id"]))
                         .order_by(EligibilityAssessment.created_at)).all()
        assert len(rows) == 2 and rows[-1].trigger.startswith("data.")
    after = elig(staff, submitted).json()
    assert after["assessment_id"] == str(rows[-1].id)
    p = after["applicants"][0]
    assert p["confidence"] == "HIGH" and any(s_["source"] == "BANK_SALARY_CREDITS" for s_ in p["sources"])
    assert any(l["source"] == "BUREAU" for l in after["obligation_lines"])
    hist = staff.c.get(f"/api/v1/applications/{submitted['id']}/eligibility/history", headers=staff.headers).json()
    assert len(hist) == 2 and hist[0]["trigger"].startswith("data.")
    assert borrower.c.get(f"/api/v1/applications/{submitted['id']}/eligibility/history", headers=borrower.headers).status_code == 403


def test_what_if_matches_full_calculation_and_stores_nothing(app, borrower, staff, submitted):
    c = app.state.container
    elig(staff, submitted)
    url = f"/api/v1/applications/{submitted['id']}/eligibility/what-if"
    w = borrower.c.get(url, params={"tenure_months": 180, "amount": "3000000"}, headers=borrower.headers).json()
    with c.db.session() as s:
        from app.intake.models import Application
        case_, people = c.eligibility._facts(s, s.get(Application, uuid.UUID(submitted["id"])))
        n = s.scalar(select(func.count()).select_from(EligibilityAssessment))
    case_.tenure, case_.amount = 180, 30_00_000 * R
    full = E.eligibility(case_, people)
    assert w["offer"] == full["offer"] and w["emi_at_offer"] == full["emi_at_offer"] and w["tenure_months"] == 180
    assert n == 1
    assert borrower.c.get(url, params={"tenure_months": 5}, headers=borrower.headers).status_code == 422


def test_coalescing_many_events_one_recompute(app, submitted):
    svc: EligibilityService = app.state.container.eligibility
    for topic in ("data.aa_fetched", "data.bureau_pulled", "document.processed") * 5:
        svc.on_event({"topic": topic, "aggregate_id": submitted["id"], "payload": {"application_id": submitted["id"]}})
    assert svc.flush() == 1
    assert svc.flush() == 0


def test_assessment_speed(app, staff, submitted):
    import time
    c = app.state.container
    c.eligibility.assess(uuid.UUID(submitted["id"]))
    t = time.perf_counter()
    for _ in range(50):
        c.eligibility.assess(uuid.UUID(submitted["id"]))  # hash hit path
    assert (time.perf_counter() - t) / 50 < 0.05


def test_indian_rupee_format():
    assert [E.rs(v * R) for v in (0, 999, 1000, 150000, 4500000, 123456789)] == ["₹0", "₹999", "₹1,000", "₹1,50,000", "₹45,00,000", "₹12,34,56,789"]


def test_recompute_reason_recorded(app, staff, submitted, monkeypatch):
    first = elig(staff, submitted).json()
    assert first["trigger"] == "on_demand"
    monkeypatch.setattr(EP, "POLICY_VERSION", "eligibility-test.9")
    again = elig(staff, submitted).json()
    assert again["assessment_id"] != first["assessment_id"] and again["trigger"] == "policy.changed"
    from app.intake.models import Application
    with app.state.container.db.session() as s:
        s.get(Application, uuid.UUID(submitted["id"])).amount_paise = 40_00_000 * R  # e.g. a counter-offer later
    third = elig(staff, submitted).json()
    assert third["trigger"] == "inputs.changed" and third["requested"] == 40_00_000 * R
