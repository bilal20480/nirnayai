"""Feature 9 — credit policy rules: language, three-valued logic, engine, rule sets, deviations, API."""

import copy
import random
import time
import uuid

import pytest
from sqlalchemy import select

from app.rules import default_policy as DP
from app.rules import engine as E
from app.rules import facts as F
from app.rules.lang import U, RuleSyntaxError, compile_expr
from app.rules.models import RuleEvaluation
from tests.conftest import Api, fill_complete

T = F.TYPES


def ev(src: str, facts: dict | None = None, want="bool"):
    fn, _ = compile_expr(src, T, want)
    return fn({k: None for k in T} | (facts or {}))


CLEAN = {"kyc.all_verified": True, "kyc.screening": "CLEAR", "kyc.worst_status": "VERIFIED", "applicant.age": 36, "applicant.employment_type": "SALARIED",
         "applicant.months_in_current_job": 48, "applicant.total_experience_months": 96, "bureau.hit": True, "bureau.score": 782, "bureau.max_dpd_12m": 0,
         "bureau.max_dpd_24m": 0, "bureau.written_off": 0, "bureau.settled": 0, "bureau.enquiries_6m": 1, "eligibility.outcome": "ELIGIBLE",
         "eligibility.ltv_pct": 60.0, "eligibility.ltv_cap_pct": 80.0, "eligibility.foir_pct": 35.5, "eligibility.foir_cap_pct": 55.0,
         "eligibility.income_confidence": "HIGH", "eligibility.bounces_6m": 0, "eligibility.eligible": 6000000, "eligibility.offer": 4500000,
         "property.type": "APARTMENT", "property.transaction_type": "BUILDER_PURCHASE", "property.occupancy": "READY", "property.valuation_stage": "DONE",
         "property.collateral_status": "FINAL", "property.check.rera": "PASS", "property.check.title": "PASS", "property.check.cersai": "PASS",
         "property.check.circle": "PASS", "property.check.inflation": "PASS", "risk.grade": "A2", "risk.pd_pct": 0.4, "fraud.band": "LOW",
         "fraud.score": 0, "fraud.review": "NONE", "documents.pending": 0, "documents.total": 8, "loan.amount": 4500000}


def facts(**over) -> dict:
    f = {k: None for k in F.SCHEMA} | CLEAN
    for k, v in over.items():
        f[k.replace("__", ".")] = v
    return f


@pytest.fixture(scope="module")
def policy():
    return E.compile_set(DP.VERSION, DP.RULES)


# ---------------------------------------------------------------- language
def test_precedence_and_arithmetic():
    assert ev("1 + 2 * 3 == 7") is True and ev("(1 + 2) * 3 == 9") is True and ev("-2 * -3 == 6") is True
    assert ev("10 / 4 == 2.5") is True and ev("not 1 > 2 and 3 >= 3") is True
    assert ev("bureau.score >= 700", {"bureau.score": 782}) is True


def test_kleene_three_valued_logic():
    # bureau.score is missing → UNKNOWN
    assert ev("bureau.score > 700") is U
    assert ev("bureau.score > 700 and 1 > 2") is False   # false and U = false
    assert ev("bureau.score > 700 and 1 < 2") is U       # true and U = U
    assert ev("bureau.score > 700 or 1 < 2") is True     # true or U = true
    assert ev("bureau.score > 700 or 1 > 2") is U        # false or U = U
    assert ev("not bureau.score > 700") is U
    assert ev("missing(bureau.score)") is True and ev("known(bureau.score)") is False  # definite on purpose
    assert ev("coalesce(bureau.score, 0) == 0") is True
    assert ev("min(bureau.score, 3) == 3") is U
    assert ev("100 / (bureau.written_off - 0) > 1", {"bureau.written_off": 0}) is U  # division by zero is unknown, not a crash
    with pytest.raises(TypeError):
        bool(U)  # UNKNOWN can never silently be treated as False


def test_membership():
    assert ev('risk.grade in ["D", "E"]', {"risk.grade": "E"}) is True
    assert ev('risk.grade not in ["D", "E"]', {"risk.grade": "A1"}) is True
    assert ev('risk.grade in ["D", "E"]') is U
    assert ev('risk.grade in ["D", eligibility.outcome]', {"risk.grade": "A1"}) is U  # could be in the unknown element


@pytest.mark.parametrize("src,msg", [
    ("bureau.scor > 700", "Unknown fact 'bureau.scor'"),
    ('bureau.score > "high"', "needs a number"),
    ('risk.grade == 3', "Cannot compare a string with a number"),
    ("bureau.score > 700 and", "Unexpected 'end of expression'"),
    ("bureau.score 700", "Unexpected '700'"),
    ('__import__("os")', "Unknown function '__import__'"),
    ("bureau.__class__ == 1", "Unknown fact"),
    ("bureau.score ; 1", "Unexpected character ';'"),
    ('risk.grade in "DE"', "must be a list"),
    ("bureau.score in [1, 2]", ""),  # valid
    ("1 + 2", "must give a bool"),
    ("min(bureau.score)", "two or more"),
    ("known(1)", "takes one fact"),
    ("(" * 45 + "1 > 0" + ")" * 45, "nested too deeply"),
    ("1 > 0 and " * 70 + "1 > 0", "longer than"),
])
def test_static_errors(src, msg):
    if not msg:
        compile_expr(src, T)
        return
    with pytest.raises(RuleSyntaxError, match=msg.replace("(", r"\(").replace("'", "'")):
        compile_expr(src, T)


def test_error_reports_position():
    with pytest.raises(RuleSyntaxError, match=r"at character 18"):
        compile_expr("bureau.score > 7 $", T)


# ---------------------------------------------------------------- engine
def test_default_policy_is_valid_and_cites_basis(policy):
    assert len(policy.rules) >= 30 and all(r.basis for r in policy.rules)
    assert {r.outcome for r in policy.rules} == set(E.OUTCOMES)


def test_nothing_known_is_incomplete_not_approved(policy):
    out = E.evaluate(policy, {k: None for k in F.SCHEMA})
    assert out["result"] == "INCOMPLETE"
    assert [x["code"] for x in out["refers"]] == ["BUREAU_PULLED"]  # missing() is definite, so this one fires
    p = {x["code"]: x for x in out["pending"]}
    assert "bureau.score" in p["BUREAU_SCORE_LOW"]["missing"] or "bureau.hit" in p["BUREAU_SCORE_LOW"]["missing"]


def test_clean_case_approves(policy):
    out = E.evaluate(policy, facts())
    assert out["result"] == "APPROVE" and out["counts"]["fired"] == 0 and out["pending"] == []


def test_precedence_knockout_beats_pending_and_refer(policy):
    out = E.evaluate(policy, facts(bureau__written_off=1, risk__grade=None, fraud__band="HIGH", fraud__review="OPEN"))
    assert out["result"] == "DECLINE" and out["knockouts"][0]["code"] == "BUREAU_WRITTEN_OFF"
    assert E.evaluate(policy, facts(risk__grade=None))["result"] == "INCOMPLETE"
    assert E.evaluate(policy, facts(fraud__band="HIGH", fraud__review="OPEN"))["result"] == "REFER"


def test_deviations_need_the_highest_authority_and_approvals_lapse(policy):
    f = facts(bureau__score=680, bureau__settled=1)
    out = E.evaluate(policy, f)
    assert out["result"] == "APPROVE_WITH_DEVIATIONS" and out["required_authority"] == "CREDIT_HEAD"
    assert {d["code"] for d in out["deviations"]} == {"BUREAU_SCORE_BORDERLINE", "BUREAU_SETTLED"}
    rules = {r.code: r for r in policy.rules}
    approvals = {c: {"facts_digest": E.facts_digest(rules[c], f), "by": "boss", "role": "admin", "at": "now", "note": "ok"}
                 for c in ("BUREAU_SCORE_BORDERLINE", "BUREAU_SETTLED")}
    assert E.evaluate(policy, f, approvals)["result"] == "APPROVE"
    moved = facts(bureau__score=660, bureau__settled=1)  # a new bureau pull changes the fact behind one approval
    out = E.evaluate(policy, moved, approvals)
    lapsed = next(d for d in out["deviations"] if d["code"] == "BUREAU_SCORE_BORDERLINE")
    assert out["result"] == "APPROVE_WITH_DEVIATIONS" and "approval_lapsed" in lapsed and out["required_authority"] == "UNDERWRITER"


def test_messages_fill_in_values_with_indian_grouping(policy):
    out = E.evaluate(policy, facts(eligibility__outcome="PARTIAL", eligibility__offer=3850000, loan__amount=4500000))
    msg = next(c["message"] for c in out["conditions"] if c["code"] == "PARTIAL_ELIGIBILITY")
    assert msg == "Offer ₹38,50,000 instead of ₹45,00,000 (counter-offer)."


def test_conditions_never_block(policy):
    out = E.evaluate(policy, facts(property__occupancy="UNDER_CONSTRUCTION", property__construction_stage_pct=None))
    assert out["result"] == "APPROVE" and out["conditions"][0]["code"] == "STAGE_DISBURSAL" and "unknown" in out["conditions"][0]["message"]


def test_rule_set_validation_errors():
    bad = copy.deepcopy(DP.RULES[:3])
    bad[1]["code"] = bad[0]["code"]
    bad[2] = {**bad[2], "outcome": "DEVIATION", "message": "Score {bureau.nope}"}
    _, errors = E.validate(bad)
    msgs = {(e["code"], e["field"]) for e in errors}
    assert (bad[0]["code"], "code") in msgs and (bad[2]["code"], "authority") in msgs and (bad[2]["code"], "message") in msgs


def test_fuzz_random_facts_never_crash(policy):
    rnd = random.Random(5)
    pools = {"number": [None, 0, 1, 29, 30, 89, 90, 649, 650, 700, 820, 55.0, 85.5], "string": [None, "A1", "E", "D", "C2", "HIGH", "LOW", "OPEN",
             "CONFIRMED", "POTENTIAL", "FAIL", "FLAG", "PASS", "DONE", "SALARIED", "PARTIAL", "NOT_ELIGIBLE", "UNDER_CONSTRUCTION"], "bool": [None, True, False]}
    for _ in range(500):
        f = {k: rnd.choice(pools[t]) for k, t in T.items()}
        out = E.evaluate(policy, f)
        assert out["result"] in ("DECLINE", "INCOMPLETE", "REFER", "APPROVE_WITH_DEVIATIONS", "APPROVE")
        if out["knockouts"]:
            assert out["result"] == "DECLINE"
        elif out["pending"]:
            assert out["result"] == "INCOMPLETE"


def test_evaluation_speed(policy):
    f = facts()
    t = time.perf_counter()
    for _ in range(2000):
        E.evaluate(policy, f)
    assert (time.perf_counter() - t) / 2000 < 0.001  # < 1 ms for ~40 rules with a full trace


# ---------------------------------------------------------------- service and API
@pytest.fixture
def submitted(borrower: Api):
    a = borrower.create()
    fill_complete(borrower, a["id"])
    r = borrower.submit(a["id"]).json()
    return {"id": r["id"], "case_no": r["case_no"]}


def admin(client, name="admin.one") -> Api:
    return Api(client, name, "admin")


def rules(api: Api, c):
    return api.c.get(f"/api/v1/applications/{c['id']}/rules", headers=api.headers)


def test_real_case_is_incomplete_with_reasons_and_staff_only(app, borrower, staff, submitted):
    assert rules(borrower, submitted).status_code == 403
    r = rules(staff, submitted)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["result"] == "INCOMPLETE" and b["rule_set"] == DP.VERSION
    assert any(x["code"] == "BUREAU_PULLED" for x in b["refers"]) and any(x["code"] == "KYC_INCOMPLETE" for x in b["refers"])
    assert b["facts"]["loan.amount"] == 5_000_000 and b["facts"]["applicant.age"] >= 30
    assert rules(staff, submitted).json()["evaluation_id"] == b["evaluation_id"]  # snapshot reused
    assert len(staff.c.get("/api/v1/rules/facts", headers=staff.headers).json()) == len(F.SCHEMA)


def test_events_evaluate_after_submission(app, submitted):
    app.state.container.relay.run_once()
    with app.state.container.db.session() as s:
        row = s.scalar(select(RuleEvaluation).where(RuleEvaluation.application_id == uuid.UUID(submitted["id"])))
        assert row is not None and row.trigger == "application.submitted"


def test_deviation_approval_by_authority_and_lapse(app, client, staff, submitted, monkeypatch):
    svc = app.state.container.rules
    current = {"f": facts(bureau__score=680, bureau__settled=1)}
    monkeypatch.setattr(svc, "_gather", lambda app_id: dict(current["f"]))
    url = f"/api/v1/applications/{submitted['id']}/rules/deviations"
    b = rules(staff, submitted).json()
    assert b["result"] == "APPROVE_WITH_DEVIATIONS" and b["required_authority"] == "CREDIT_HEAD"
    assert staff.c.post(f"{url}/BUREAU_SETTLED/approve", json={"note": "Settled card from 2019, paid since."}, headers=staff.headers).status_code == 403
    assert staff.c.post(f"{url}/BUREAU_SCORE_BORDERLINE/approve", json={"note": "short"}, headers=staff.headers).status_code == 422
    r = staff.c.post(f"{url}/BUREAU_SCORE_BORDERLINE/approve", json={"note": "Long clean salary history offsets the score."}, headers=staff.headers)
    assert r.status_code == 200 and r.json()["required_authority"] == "CREDIT_HEAD"
    boss = admin(client)
    r = boss.c.post(f"{url}/BUREAU_SETTLED/approve", json={"note": "Settled card from 2019, paid since."}, headers=boss.headers)
    assert r.status_code == 200 and r.json()["result"] == "APPROVE"
    assert boss.c.post(f"{url}/BUREAU_SETTLED/approve", json={"note": "again again again"}, headers=boss.headers).status_code == 409
    current["f"] = facts(bureau__score=660, bureau__settled=1)  # new bureau pull
    after = rules(staff, submitted).json()
    assert after["result"] == "APPROVE_WITH_DEVIATIONS" and after["trigger"] == "inputs.changed"
    assert any("approval_lapsed" in d for d in after["deviations"])


def test_rule_set_lifecycle_maker_checker_and_backtest(app, client, borrower, staff, submitted, monkeypatch):
    svc = app.state.container.rules
    monkeypatch.setattr(svc, "_gather", lambda app_id: facts(loan__amount=5_000_000))
    assert rules(staff, submitted).json()["result"] == "APPROVE"
    maker, checker = admin(client, "admin.maker"), admin(client, "admin.checker")
    new_rules = DP.RULES + [{"code": "AMOUNT_CAP_PILOT", "title": "Pilot cap on loan size", "category": "OTHER", "outcome": "KNOCKOUT",
                             "fires_if": "loan.amount > 4000000", "message": "₹{loan.amount} is above the ₹40,00,000 pilot cap.", "basis": "Pilot note 7"}]
    assert staff.c.post("/api/v1/rules/sets", json={"rules": new_rules}, headers=staff.headers).status_code == 403
    bad = staff.c.post("/api/v1/rules/validate", json={"rules": [{**new_rules[-1], "fires_if": "loan.amont > 1"}]}, headers=staff.headers).json()
    assert bad["valid"] is False and "loan.amont" in bad["errors"][0]["message"]
    r = maker.c.post("/api/v1/rules/sets", json={"rules": [{**new_rules[-1], "fires_if": "loan.amount >"}]}, headers=maker.headers)
    assert r.status_code == 422 and r.json()["errors"]
    r = maker.c.post("/api/v1/rules/sets", json={"rules": new_rules, "note": "Pilot cap", "based_on": DP.VERSION}, headers=maker.headers)
    assert r.status_code == 201, r.text
    version = r.json()["version"]
    assert version == "credit-policy-2026.12.2" and r.json()["status"] == "DRAFT"
    sim = staff.c.post(f"/api/v1/rules/sets/{version}/simulate", headers=staff.headers).json()
    assert sim["changed_count"] >= 1 and sim["changed"][0]["to"] == "DECLINE" and "AMOUNT_CAP_PILOT" in sim["changed"][0]["newly_fired"]
    assert maker.c.post(f"/api/v1/rules/sets/{version}/approve", json={}, headers=maker.headers).status_code == 409  # not submitted yet
    assert maker.c.post(f"/api/v1/rules/sets/{version}/submit", headers=maker.headers).status_code == 200
    assert maker.c.post(f"/api/v1/rules/sets/{version}/approve", json={}, headers=maker.headers).status_code == 403  # maker-checker
    r = checker.c.post(f"/api/v1/rules/sets/{version}/approve", json={"note": "Back-test reviewed"}, headers=checker.headers)
    assert r.status_code == 200 and r.json()["status"] == "ACTIVE"
    sets = {x["version"]: x["status"] for x in staff.c.get("/api/v1/rules/sets", headers=staff.headers).json()}
    assert sets[DP.VERSION] == "RETIRED" and sets[version] == "ACTIVE"
    after = rules(staff, submitted).json()
    assert after["result"] == "DECLINE" and after["rule_set"] == version and after["trigger"] == "rules.changed"
    assert after["knockouts"][0]["message"] == "₹50,00,000 is above the ₹40,00,000 pilot cap."


def test_reject_needs_reason(client, staff):
    maker, checker = admin(client, "admin.maker"), admin(client, "admin.checker")
    v = maker.c.post("/api/v1/rules/sets", json={"rules": DP.RULES[:5]}, headers=maker.headers).json()["version"]
    maker.c.post(f"/api/v1/rules/sets/{v}/submit", headers=maker.headers)
    assert checker.c.post(f"/api/v1/rules/sets/{v}/reject", json={"note": "no"}, headers=checker.headers).status_code == 422
    r = checker.c.post(f"/api/v1/rules/sets/{v}/reject", json={"note": "Drops the KYC rules; not acceptable."}, headers=checker.headers)
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert staff.c.get(f"/api/v1/rules/sets/{v}", headers=staff.headers).json()["rules_count"] == 5
