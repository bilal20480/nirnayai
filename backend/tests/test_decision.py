"""Feature 10 — credit decision: matrix, pricing, recommendation, STP, dual control, stale guard, reasons."""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.decision import engine as DE
from app.decision import policy as DP
from app.decision.models import CreditDecision
from app.intake.models import StatusHistory
from tests.conftest import Api, fill_complete
from tests.test_rules import facts as rule_facts

LAKH = 1_00_000


# ---------------------------------------------------------------- pure
@pytest.mark.parametrize("amount,grade,level", [
    (45 * LAKH, "A1", 1), (50 * LAKH, "B2", 1), (50 * LAKH + 1, "A1", 2), (45 * LAKH, "C1", 2), (45 * LAKH, "C2", 3),
    (150 * LAKH, "C1", 2), (300 * LAKH, "A1", 3), (45 * LAKH, "D", 3), (600 * LAKH, "A1", 4), (1000 * LAKH, "A1", 4), (1001 * LAKH, "A1", 0),
    (2000 * LAKH, "A1", 0), (45 * LAKH, "E", 0),
])
def test_delegation_matrix(amount, grade, level):
    assert DE.matrix_level(amount, grade) == level


def test_pricing_by_grade():
    assert DE.price(Decimal("8.75"), "A1") == Decimal("8.75") and DE.price(Decimal("8.75"), "C2") == Decimal("9.65")
    assert [DE.price(Decimal("8"), g) for g in DP.GRADES[:-1]] == sorted(DE.price(Decimal("8"), g) for g in DP.GRADES[:-1])


def _rules(result="APPROVE", **parts):
    return {"result": result, "knockouts": [], "refers": [], "deviations": [], "conditions": [], "pending": [], **parts}


ELIG = {"offer": 45 * LAKH * 100, "rate_pa": "8.75", "tenure_months": 240}
CLEAN = rule_facts(property__collateral_status="FINAL", eligibility__income_confidence="HIGH")


def test_recommendations():
    assert DE.recommend(_rules("DECLINE", knockouts=[{"code": "X", "title": "x", "category": "BUREAU"}]), CLEAN, ELIG)["recommendation"] == "DECLINE"
    inc = DE.recommend(_rules("INCOMPLETE", pending=[{"code": "P", "title": "p", "missing": ["risk.grade"]}]), CLEAN, ELIG)
    assert inc["recommendation"] == "INCOMPLETE" and not inc["can_approve"]
    dev = {"code": "D1", "title": "d", "category": "BUREAU", "authority": "CREDIT_MANAGER"}
    assert DE.recommend(_rules("APPROVE_WITH_DEVIATIONS", deviations=[dev]), CLEAN, ELIG)["recommendation"] == "PENDING_DEVIATIONS"
    approved = DE.recommend(_rules("APPROVE", deviations=[{**dev, "approval": {"by": "m"}}]), CLEAN, ELIG)
    assert approved["recommendation"] == "APPROVE" and approved["required_level"] == 2  # sanctioner ≥ deviation authority
    ref = DE.recommend(_rules("REFER", refers=[{"code": "DOCUMENTS_PENDING", "title": "d", "category": "DOCUMENTS"}]), CLEAN, ELIG)
    assert ref["recommendation"] == "REFER" and ref["can_approve"] and ref["required_level"] == DP.REFERRAL_OVERRIDE_LEVEL
    fr = DE.recommend(_rules("REFER", refers=[{"code": "FRAUD_REFERRAL", "title": "f", "category": "FRAUD"}]), CLEAN, ELIG)
    assert fr["recommendation"] == "REFER" and not fr["can_approve"] and fr["referrals"][0]["overridable"] is False
    ok = DE.recommend(_rules(), CLEAN, ELIG)
    assert ok["recommendation"] == "APPROVE" and ok["required_authority"] == "UNDERWRITER" and ok["terms"]["rate_pa"] == "8.80"


@pytest.mark.parametrize("change", [
    {}, {"risk.grade": "B1"}, {"fraud.band": "MEDIUM"}, {"eligibility.income_confidence": "MEDIUM"},
    {"property.collateral_status": "PROVISIONAL"}, {"loan.amount": 50 * LAKH + 100},
])
def test_stp_mandate(change):
    f = {**CLEAN, **change}
    elig = {**ELIG, "offer": (f["loan.amount"] or 0) * 100}
    r = DE.recommend(_rules(), f, elig)
    assert r["stp_eligible"] is (change == {})
    assert DE.recommend(_rules(), CLEAN, {**ELIG, "offer": 30 * LAKH * 100})["stp_eligible"] is False  # counter-offer → people decide


def test_borrower_reasons_hide_fraud_and_sanctions_detail():
    reasons, bureau = DE.borrower_reasons([{"code": "FRAUD_CONFIRMED", "title": "t", "category": "FRAUD", "message": "FCU confirmed forged slips"},
                                          {"code": "KYC_SANCTIONS_MATCH", "title": "t", "category": "KYC", "message": "matched OFAC list"}], [], "A1")
    assert reasons == [DP.BORROWER_TEXT["FRAUD"], DP.BORROWER_TEXT["KYC"]] and bureau is False
    reasons, bureau = DE.borrower_reasons([{"code": "BUREAU_WRITTEN_OFF", "title": "t", "category": "BUREAU", "message": "1 written-off account(s)."}], [], "B1")
    assert reasons == ["1 written-off account(s)."] and bureau is True
    reasons, bureau = DE.borrower_reasons([], [{"key": "WORST_DPD_24M", "message": "A payment was late", "points_lost": 30}], "C1")
    assert "outside our current lending policy" in reasons[0] and reasons[1] == "A payment was late." and bureau is True


# ---------------------------------------------------------------- service
@pytest.fixture
def case(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    r = borrower.submit(a["id"]).json()
    return {"id": r["id"], "case_no": r["case_no"]}


@pytest.fixture
def control(app, monkeypatch):
    """Drive the facts behind rules (and the offer behind the terms) from the test."""
    c = app.state.container
    state = {"facts": dict(CLEAN), "offer": None}
    monkeypatch.setattr(c.rules, "_gather", lambda app_id: dict(state["facts"]))
    orig = c.decision._evidence

    def evidence(app_id):
        ev, e, ctx = orig(app_id)
        if state["offer"] is not None:
            ctx = {**ctx, "elig": {**ctx["elig"], "offer": state["offer"], "rate_pa": "8.75", "tenure_months": 240}}
        return ev, e, ctx
    monkeypatch.setattr(c.decision, "_evidence", evidence)
    return state


def role(client, user, r) -> Api:
    return Api(client, user, r)


def view(api: Api, c):
    r = api.c.get(f"/api/v1/applications/{c['id']}/decision", headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


def approve(api: Api, c, ev, note="Clean salaried case, all checks passed.", **notes):
    return api.c.post(f"/api/v1/applications/{c['id']}/decision/approve", json={"evaluation_id": ev, "note": note, "referral_notes": notes}, headers=api.headers)


def decline(api: Api, c, ev, note="Declined under the credit policy after review."):
    return api.c.post(f"/api/v1/applications/{c['id']}/decision/decline", json={"evaluation_id": ev, "note": note}, headers=api.headers)


def test_real_case_is_incomplete_and_borrower_sees_nothing_yet(borrower, staff, case):
    assert view(borrower, case) == {"status": "SUBMITTED", "decision": None}
    v = view(staff, case)
    assert v["recommendation"] == "INCOMPLETE" and v["you_can_approve"] is False and v["pending"]
    assert set(v["evidence"]) >= {"rules", "eligibility", "risk", "fraud", "decision_policy"}
    r = approve(staff, case, v["evaluation_id"])
    assert r.status_code == 409 and "cannot be approved" in r.json()["detail"]


def test_approve_within_authority_records_everything(app, borrower, staff, case, control):
    control["facts"]["loan.amount"] = 45 * LAKH
    control["offer"] = 45 * LAKH * 100
    v = view(staff, case)
    assert v["recommendation"] == "APPROVE" and v["required_authority"] == "UNDERWRITER" and v["you_can_approve"]
    assert approve(staff, case, str(uuid.uuid4())).status_code == 409  # stale view
    assert approve(staff, case, v["evaluation_id"], note="ok").status_code == 422
    r = approve(staff, case, v["evaluation_id"])
    assert r.status_code == 200, r.text
    d = r.json()["decision"]
    assert r.json()["status"] == "APPROVED" and d["amount"] == 45 * LAKH * 100 and d["rate_pa"] == "8.80" and d["channel"] == "MANUAL"
    assert d["evidence"]["rules"]["id"] == v["evaluation_id"] and d["decided_by"][0]["by"] == "uw-priya"
    assert approve(staff, case, v["evaluation_id"]).status_code == 409  # decided once
    b = view(borrower, case)
    assert b["status"] == "APPROVED" and b["decision"]["emi"] > 0 and "staff_reasons" not in b["decision"] and "evidence" not in b["decision"]
    with app.state.container.db.session() as s:
        h = s.scalars(select(StatusHistory).where(StatusHistory.application_id == uuid.UUID(case["id"])).order_by(StatusHistory.created_at)).all()
        assert h[-1].to_status == "APPROVED" and h[-1].action == "approve"
    counts = staff.c.get("/api/v1/queue/counts", headers=staff.headers).json()
    assert counts["APPROVED"] >= 1
    # the borrower can still turn the offer down (re-read first: the decision bumped the version)
    borrower.get(case["id"])
    w = borrower.call("POST", f"/api/v1/applications/{case['id']}/withdraw", app_id=case["id"], json={"reason": "Found a better offer"})
    assert w.status_code == 200 and w.json()["status"] == "WITHDRAWN"


def test_case_change_invalidates_the_view(staff, case, control):
    control["offer"] = 45 * LAKH * 100
    control["facts"]["loan.amount"] = 45 * LAKH
    v = view(staff, case)
    control["facts"]["bureau.enquiries_6m"] = 2  # a new bureau pull lands
    r = approve(staff, case, v["evaluation_id"])
    assert r.status_code == 409 and "changed since you opened it" in r.json()["detail"]


def test_referral_needs_credit_manager_and_observations(client, staff, case, control):
    control["offer"] = 45 * LAKH * 100
    control["facts"].update({"loan.amount": 45 * LAKH, "documents.pending": 2})
    v = view(staff, case)
    assert v["recommendation"] == "REFER" and v["required_authority"] == "CREDIT_MANAGER" and not v["you_can_approve"]
    assert approve(staff, case, v["evaluation_id"]).status_code == 403
    cm = role(client, "cm-anita", "credit_manager")
    r = approve(cm, case, v["evaluation_id"])
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "referral_notes.DOCUMENTS_PENDING"
    r = approve(cm, case, v["evaluation_id"], DOCUMENTS_PENDING="Originals seen at branch; uploads pending re-scan.")
    assert r.status_code == 200 and r.json()["decision"]["referral_notes"]["DOCUMENTS_PENDING"].startswith("Originals")


def test_fraud_referral_cannot_be_overridden(client, case, control):
    control["offer"] = 45 * LAKH * 100
    control["facts"].update({"loan.amount": 45 * LAKH, "fraud.band": "HIGH", "fraud.review": "OPEN", "fraud.score": 70})
    boss = role(client, "head-ravi", "admin")
    v = view(boss, case)
    assert v["recommendation"] == "REFER" and not v["can_approve"]
    assert approve(boss, case, v["evaluation_id"], FRAUD_REFERRAL="I am sure it is fine.").status_code == 409


def test_committee_needs_two_different_approvers(client, staff, case, control):
    control["offer"] = 600 * LAKH * 100
    control["facts"]["loan.amount"] = 600 * LAKH
    a1, a2 = role(client, "head-ravi", "admin"), role(client, "head-sunita", "admin")
    v = view(a1, case)
    assert v["required_authority"] == "CREDIT_COMMITTEE" and v["signatures_needed"] == 2
    assert approve(staff, case, v["evaluation_id"]).status_code == 403
    r = approve(a1, case, v["evaluation_id"], note="Committee: strong income and collateral.")
    assert r.status_code == 200 and r.json()["awaiting"] == "SECOND_SIGNATURE"
    assert view(a2, case)["first_signature"]["by"] == "head-ravi"
    assert approve(a1, case, v["evaluation_id"], note="Signing again myself.").status_code == 409
    r = approve(a2, case, v["evaluation_id"], note="Concur with the committee note.")
    assert r.status_code == 200 and [x["by"] for x in r.json()["decision"]["decided_by"]] == ["head-ravi", "head-sunita"]
    assert r.json()["decision"]["authority"] == "CREDIT_COMMITTEE"


def test_decline_with_knockout_gives_borrower_reasons_and_bureau_notice(app, borrower, staff, case, control):
    from tests.test_connectors import post
    post(borrower, f"/applicants/{borrower.get(case['id'])['applicants'][0]['id']}/bureau/pull")
    control["facts"]["bureau.written_off"] = 1
    v = view(staff, case)
    assert v["recommendation"] == "DECLINE"
    assert decline(staff, case, v["evaluation_id"], note="too short").status_code == 422
    r = decline(staff, case, v["evaluation_id"])
    assert r.status_code == 200 and r.json()["status"] == "DECLINED"
    b = view(borrower, case)["decision"]
    assert b["outcome"] == "DECLINED" and "1 written-off account(s) in the credit history." in b["reasons"]
    assert b["bureau_notice"] and "free copy" in b["bureau_notice"]["text"] and "staff_reasons" not in b


def test_decline_needs_complete_facts_or_a_knockout(staff, case):
    v = view(staff, case)
    assert v["recommendation"] == "INCOMPLETE"
    assert decline(staff, case, v["evaluation_id"]).status_code == 409


def test_judgement_decline_of_an_approvable_case(borrower, staff, case, control):
    control["offer"] = 45 * LAKH * 100
    control["facts"]["loan.amount"] = 45 * LAKH
    v = view(staff, case)
    r = decline(staff, case, v["evaluation_id"], note="Employer under insolvency proceedings per news; judgement decline.")
    assert r.status_code == 200
    reasons = view(borrower, case)["decision"]["reasons"]
    assert "outside our current lending policy" in reasons[0]


def test_straight_through_processing(app, case, control):
    c = app.state.container
    control["offer"] = 30 * LAKH * 100
    control["facts"]["loan.amount"] = 30 * LAKH
    c.decision.stp_enabled = False
    c.decision.on_event({"topic": "rules.evaluated", "payload": {"application_id": case["id"], "result": "APPROVE"}})
    assert c.decision.flush() == 0
    c.decision.stp_enabled = True
    c.decision.on_event({"topic": "rules.evaluated", "payload": {"application_id": case["id"], "result": "REFER"}})
    assert c.decision.flush() == 0  # only APPROVE results are candidates
    c.decision.on_event({"topic": "rules.evaluated", "payload": {"application_id": case["id"], "result": "APPROVE"}})
    assert c.decision.flush() == 1
    with c.db.session() as s:
        d = s.scalar(select(CreditDecision).where(CreditDecision.application_id == uuid.UUID(case["id"])))
        assert d.outcome == "APPROVED" and d.channel == "STP" and d.decided_by[0]["by"] == "system" and d.evidence["rules"]["result"] == "APPROVE"


def test_borrower_cannot_decide(borrower, case):
    assert approve(borrower, case, str(uuid.uuid4())).status_code == 403
    other = Api(borrower.c, "someone-else")
    assert other.c.get(f"/api/v1/applications/{case['id']}/decision", headers=other.headers).status_code == 404
