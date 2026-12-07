"""Feature 15 — monitoring: PSI/CSI drift, ops health, loan early warnings, alert lifecycle."""

import math
import random
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.connectors.models import FinAccount, FinTransaction
from app.core.time import utcnow
from app.intake.models import Application, OutboxEvent
from app.monitoring import drift as DR
from app.monitoring import policy as MP
from app.monitoring.models import MonitoringAlert
from app.risk.models import RiskAssessment
from app.workbench.models import CaseNote
from tests.conftest import Api, fill_complete
from tests.test_rules import facts as rule_facts


# ---------------------------------------------------------------- pure
def test_psi_values_and_bands():
    e = [0.1] * 10
    assert DR.psi(e, e) == 0.0
    a = [0.2, 0.2, 0.1, 0.1, 0.1, 0.1, 0.05, 0.05, 0.05, 0.05]
    assert DR.psi(e, a) == pytest.approx(sum((x - 0.1) * math.log(x / 0.1) for x in a), abs=1e-4)
    assert DR.psi([0.5, 0.5], [1.0, 0.0]) > 0.25  # empty bin is floored, not infinite
    assert DR.band(None, 0.1, 0.25) == "INSUFFICIENT_DATA" and DR.band(0.05, 0.1, 0.25) == "STABLE"
    assert DR.band(0.1, 0.1, 0.25) == "MONITOR" and DR.band(0.3, 0.1, 0.25) == "SHIFT"


def test_score_bins_follow_cut_points():
    assert DR.score_bins([10, 20, 20.5, 30, 99], [20, 30]) == [1, 2, 2]  # bisect_right: a score on a cut goes up
    assert DR.shares([0, 0]) == [0.0, 0.0]


# ---------------------------------------------------------------- model drift
def _scored_apps(app, scores, line_bins=None):
    """Insert minimal applications with a risk snapshot each (synthetic population)."""
    c = app.state.container
    with c.db.session() as s:
        for i, sc in enumerate(scores):
            a = Application(case_no=f"M-{uuid.uuid4().hex[:8]}", owner_id="load", channel="ONLINE", product="HOME_LOAN", purpose="PURCHASE_BUILDER",
                            status="SUBMITTED", version=1, property={})
            s.add(a)
            s.flush()
            lines = [{"key": k, "bin": b} for k, b in (line_bins or {}).items()]
            s.add(RiskAssessment(application_id=a.id, inputs_hash=uuid.uuid4().hex, model_version="x", trigger="t", grade="B1", pd=0.01,
                                 inputs={}, result={"score": sc, "lines": lines}))


def _training_like(cuts, n):
    """n scores spread evenly over the 10 training deciles."""
    rnd = random.Random(1)
    edges = [cuts[0] - 40] + cuts + [cuts[-1] + 40]
    return [rnd.uniform(edges[i % 10], edges[i % 10 + 1] - 0.01) for i in range(n)]


def test_stable_population_insufficient_then_shift_raises_and_clears(app):
    c = app.state.container
    cuts = c.risk.model()["score_baseline"]["deciles"]
    staff = Principal()
    assert c.monitoring.model(staff, 90)["score_band"] == "INSUFFICIENT_DATA"
    _scored_apps(app, _training_like(cuts, 200))
    m = c.monitoring.model(staff, 90)
    assert m["sample"] == 200 and m["score_band"] == "STABLE" and m["score_psi"] < 0.02
    _scored_apps(app, [cuts[0] - 30] * 300)  # a flood of low scores
    r = c.monitoring.run_cycle("test")
    assert r["summary"]["score_band"] == "SHIFT" and r["counts"]["raised"] >= 1
    with c.db.session() as s:
        a = s.scalar(select(MonitoringAlert).where(MonitoringAlert.code == "SCORE_PSI"))
        assert a.status == "OPEN" and a.severity == "RED" and a.detail["psi"] > MP.PSI_SHIFT
        s.execute(RiskAssessment.__table__.delete().where(RiskAssessment.result["score"].as_float() < cuts[0] - 20))
    again = c.monitoring.run_cycle("test")
    assert again["summary"]["score_band"] == "STABLE" and again["counts"]["resolved"] >= 1
    with c.db.session() as s:
        a = s.scalar(select(MonitoringAlert).where(MonitoringAlert.code == "SCORE_PSI"))
        assert a.status == "RESOLVED" and a.resolved_by == "system"


def test_characteristic_drift_is_ranked_first(app):
    c = app.state.container
    cuts = c.risk.model()["score_baseline"]["deciles"]
    _scored_apps(app, _training_like(cuts, 100), line_bins={"CARD_UTILISATION": "b3"})  # everyone above 90 % utilisation
    m = c.monitoring.model(Principal(), 90)
    top = m["characteristics"][0]
    assert top["key"] == "CARD_UTILISATION" and top["band"] == "SHIFT"
    assert any(x["code"] == "CHARACTERISTIC_CSI" and x["subject"] == "CARD_UTILISATION" for x in m["alerts"])


# ---------------------------------------------------------------- ops
def test_ops_thresholds(app):
    c = app.state.container
    with c.db.session() as s:
        s.add(OutboxEvent(topic="x.test", aggregate_id="a", payload={}, status="DEAD", attempts=10))
        s.add(OutboxEvent(topic="x.test", aggregate_id="b", payload={}, status="PENDING", created_at=utcnow() - timedelta(minutes=40),
                          next_attempt_at=utcnow() + timedelta(days=1)))
    o = c.monitoring.ops(Principal())
    assert o["metrics"]["dead_events"] == 1 and o["status"]["dead_events"] == "AMBER"
    assert o["metrics"]["outbox_lag_seconds"] > 1800 and o["status"]["outbox_lag_seconds"] == "RED"
    c.monitoring.run_cycle("test")
    codes = {a.code for a in _alerts(app)}
    assert {"DEAD_EVENTS", "OUTBOX_LAG_SECONDS"} <= codes


def _alerts(app):
    with app.state.container.db.session() as s:
        return list(s.scalars(select(MonitoringAlert).where(MonitoringAlert.status != "RESOLVED")))


# ---------------------------------------------------------------- loan early warnings
@pytest.fixture
def sanctioned_loan(app, client, borrower, monkeypatch):
    """An approved loan with a real bureau report at decision time; the rules saw clean facts."""
    c = app.state.container

    def gather(app_id):
        c.eligibility.assess(app_id)
        c.risk.assess(app_id)
        c.fraud.assess(app_id)
        return rule_facts(loan__amount=20 * 1_00_000, bureau__score=780, bureau__enquiries_6m=1)
    monkeypatch.setattr(c.rules, "_gather", gather)
    a = borrower.create()
    fill_complete(borrower, a["id"])
    case = borrower.submit(a["id"]).json()
    aid = case["applicants"][0]["id"]
    assert borrower.c.post(f"/api/v1/applicants/{aid}/bureau/pull", headers=borrower.headers).status_code in (200, 201)
    uw = Api(client, "priya.uw", "underwriter")
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    assert uw.c.post(f"/api/v1/applications/{case['id']}/decision/approve", headers=uw.headers,
                     json={"evaluation_id": v["evaluation_id"], "note": "Approve for the monitoring test."}).status_code == 200
    for _ in range(3):
        c.relay.run_once()
    return {"id": case["id"], "case_no": case["case_no"], "aid": aid, "uw": uw}


def test_healthy_loan_is_green(app, sanctioned_loan):
    uw = sanctioned_loan["uw"]
    r = uw.c.get(f"/api/v1/applications/{sanctioned_loan['id']}/monitoring", headers=uw.headers).json()
    assert r["monitored"] and r["ews"] == "GREEN" and r["signals"] == [] and r["reference"] == "decision snapshot"
    port = uw.c.get("/api/v1/monitoring/portfolio", headers=uw.headers).json()
    assert port["counts"]["GREEN"] >= 1


def test_simulated_bureau_deterioration_raises_red_and_notes_the_case(app, sanctioned_loan):
    uw = sanctioned_loan["uw"]
    r = uw.c.post(f"/api/v1/dev/monitoring/simulate/{sanctioned_loan['id']}", json={"kind": "SCORE_DROP"}, headers=uw.headers)
    assert r.status_code == 200, r.text
    assert r.json()["ews"] == "RED" and {s["code"] for s in r.json()["signals"]} >= {"SCORE_DROP"}
    alerts = uw.c.get("/api/v1/monitoring/alerts?scope=LOAN", headers=uw.headers).json()
    a = next(x for x in alerts["alerts"] if x["code"] == "SCORE_DROP")
    assert a["severity"] == "RED" and a["subject"] == sanctioned_loan["case_no"] and alerts["active"]["RED"] >= 1
    c = app.state.container
    with c.db.session() as s:
        assert s.scalar(select(CaseNote).where(CaseNote.application_id == uuid.UUID(sanctioned_loan["id"]), CaseNote.author == "monitoring")) is not None
        assert s.scalar(select(OutboxEvent).where(OutboxEvent.topic == "monitoring.alert_raised")) is not None
    # lifecycle: acknowledge, recurring keeps one alert, resolve needs a note
    assert uw.c.post(f"/api/v1/monitoring/alerts/{a['id']}/ack", json={"note": "Calling the borrower"}, headers=uw.headers).json()["status"] == "ACKNOWLEDGED"
    c.monitoring.recheck_loan(uuid.UUID(sanctioned_loan["id"]))
    same = [x for x in uw.c.get("/api/v1/monitoring/alerts?scope=LOAN", headers=uw.headers).json()["alerts"] if x["code"] == "SCORE_DROP"]
    assert len(same) == 1 and same[0]["occurrences"] >= 2 and same[0]["status"] == "ACKNOWLEDGED"
    assert uw.c.post(f"/api/v1/monitoring/alerts/{a['id']}/resolve", json={"note": "x"}, headers=uw.headers).status_code == 422
    assert uw.c.post(f"/api/v1/monitoring/alerts/{a['id']}/resolve", json={"note": "Borrower explained; monitoring."}, headers=uw.headers).json()["status"] == "RESOLVED"


def test_loan_stacking_and_bank_signals(app, sanctioned_loan):
    uw = sanctioned_loan["uw"]
    r = uw.c.post(f"/api/v1/dev/monitoring/simulate/{sanctioned_loan['id']}", json={"kind": "LOAN_STACKING"}, headers=uw.headers).json()
    assert any(s["code"] == "LOAN_STACKING" and s["severity"] == "AMBER" for s in r["signals"])
    c = app.state.container
    with c.db.session() as s:  # salary in Aug–Sep, nothing in Oct–Nov, two bounces in Nov
        acct = FinAccount(application_id=uuid.UUID(sanctioned_loan["id"]), applicant_id=uuid.UUID(sanctioned_loan["aid"]), account_hmac=uuid.uuid4().hex,
                          masked_number="XXXX1111", sources=["AA"])
        s.add(acct)
        s.flush()
        rows = [(date(2026, 8, 1), "CREDIT", 150000_00, "SALARY ACME LTD"), (date(2026, 9, 1), "CREDIT", 150000_00, "SALARY ACME LTD"),
                (date(2026, 10, 3), "DEBIT", 5000_00, "UPI GROCERY"), (date(2026, 11, 5), "DEBIT", 39000_00, "NACH RETURN INSUFFICIENT FUNDS"),
                (date(2026, 11, 6), "DEBIT", 39000_00, "ECS BOUNCE CHARGES")]
        for i, (d, direction, amt, narr) in enumerate(rows):
            s.add(FinTransaction(account_id=acct.id, txn_key=f"k{i}", txn_date=d, amount_paise=amt, direction=direction, narration=narr, source="AA"))
    report = c.monitoring.recheck_loan(uuid.UUID(sanctioned_loan["id"]), today_month="2026-12")
    codes = {s["code"] for s in report["signals"]}
    assert {"SALARY_STOPPED", "BOUNCES", "LOAN_STACKING"} <= codes


def test_reconcile_is_idempotent_and_staff_only(app, client, borrower, sanctioned_loan):
    c = app.state.container
    c.monitoring.run_cycle("test")
    second = c.monitoring.run_cycle("test")
    assert second["counts"]["raised"] == 0
    s = sanctioned_loan["uw"].c.get("/api/v1/monitoring/summary", headers=sanctioned_loan["uw"].headers).json()
    assert s["last_run"]["trigger"] == "test" and s["policy_version"] == MP.POLICY_VERSION
    assert borrower.c.get("/api/v1/monitoring/alerts", headers=borrower.headers).status_code == 403
    uw = sanctioned_loan["uw"]
    assert uw.c.post("/api/v1/monitoring/run", headers=uw.headers).status_code == 403
    admin = Api(client, "head.ravi", "admin")
    assert admin.c.post("/api/v1/monitoring/run", headers=admin.headers).status_code == 200
    assert uw.c.get("/api/v1/monitoring/model?window_days=3", headers=uw.headers).status_code == 422


def Principal():  # noqa: N802 — a staff principal for direct service calls
    from app.core.auth import Principal as P, Role
    return P("priya.uw", Role.UNDERWRITER)
