"""Feature 16 — dashboard: exactly-once rollups, backfill, TAT histogram, KPIs, funnel, live book."""

import random
import time
import uuid
from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import func, select

from app.core.time import today_ist, utcnow
from app.dashboard import service as DS
from app.dashboard.models import MetricDaily
from app.intake.models import OutboxEvent
from tests.conftest import Api
from tests.test_sanction import accepted, code_for, post  # noqa: F401  (fixture)


# ---------------------------------------------------------------- pure
def test_tat_buckets_and_quantiles_within_bucket_error():
    assert DS.tat_bucket(0.5) == 0 and DS.tat_bucket(1) == 0 and DS.tat_bucket(1.01) == 1 and DS.tat_bucket(400) == len(DS.TAT_EDGES)
    rnd = random.Random(2)
    hours = [rnd.lognormvariate(3, 0.8) for _ in range(2000)]
    buckets = [0] * (len(DS.TAT_EDGES) + 1)
    for h in hours:
        buckets[DS.tat_bucket(h)] += 1
    for q in (0.5, 0.9):
        exact = float(np.quantile(hours, q))
        b = DS.tat_bucket(exact)
        lo = 0 if b == 0 else DS.TAT_EDGES[b - 1]
        hi = DS.TAT_EDGES[b] if b < len(DS.TAT_EDGES) else DS.TAT_EDGES[-1] * 2
        assert abs(DS.tat_quantile(buckets, q) - exact) <= hi - lo  # error bounded by the bucket width
    assert DS.tat_quantile([0] * 15, 0.5) is None


# ---------------------------------------------------------------- rollup
def _event(topic, payload, created=None):
    return {"id": str(uuid.uuid4()), "topic": topic, "aggregate_id": payload.get("application_id", "x"), "payload": payload,
            "created_at": (created or utcnow()).isoformat()}


def _sum(app, metric, dim="ALL"):
    with app.state.container.db.session() as s:
        return s.scalar(select(func.coalesce(func.sum(MetricDaily.value), 0)).where(MetricDaily.metric == metric, MetricDaily.dim == dim))


def test_each_event_counts_exactly_once(app):
    d = app.state.container.dashboard
    ev = _event("fraud.confirmed", {})
    assert d.apply(ev) is True and d.apply(ev) is False and d.apply(dict(ev)) is False  # redelivery is ignored
    assert _sum(app, "fraud_confirmed") == 1
    assert d.apply(_event("risk.assessed", {})) is False  # not a dashboard topic
    d.on_event(_event("monitoring.alert_raised", {"severity": "RED"}))
    d.on_event(_event("monitoring.alert_raised", {"severity": "AMBER"}))
    assert d.flush() == 2 and _sum(app, "red_alerts") == 1


def test_backfill_replays_the_outbox_once_and_relay_does_not_double_count(app):
    c = app.state.container
    with c.db.session() as s:
        s.query(MetricDaily).delete()
        ids = []
        for _ in range(3):
            e = OutboxEvent(topic="fraud.confirmed", aggregate_id=str(uuid.uuid4()), payload={}, status="PENDING")
            s.add(e)
            s.flush()
            ids.append(e.id)
    assert c.dashboard.backfill() == 3 and _sum(app, "fraud_confirmed") == 3
    assert c.dashboard.backfill() == 0  # only when empty
    c.relay.run_once()  # the same pending events are now delivered for real
    assert _sum(app, "fraud_confirmed") == 3


# ---------------------------------------------------------------- full flow
def test_flow_from_submission_to_sanction(app, borrower, accepted):  # noqa: F811
    post(borrower, accepted, "code")
    post(borrower, accepted, "sign", {"code": code_for(borrower, accepted), "consent": True})
    for _ in range(3):
        app.state.container.relay.run_once()
    uw = accepted["uw"]
    r = uw.c.get("/api/v1/dashboard?days=7", headers=uw.headers)
    assert r.status_code == 200, r.text
    d = r.json()
    k = d["kpis"]
    assert k["submitted"] >= 1 and k["approved"] == 1 and k["decided"] == 1 and k["approval_rate_pct"] == 100.0
    assert k["offers_accepted"] == 1 and k["offer_acceptance_pct"] == 100.0 and k["sanctioned"] == 1 and k["sanctioned_amount"] > 0
    assert k["tat_p50_hours"] is not None and sum(k["tat_buckets"]) == 1
    f = {x["stage"]: x for x in d["funnel"]}
    assert f["sanctioned"]["count"] == 1 and f["approved"]["step_pct"] == 100.0
    assert len(d["series"]) == 7 and d["series"][-1]["day"] == today_ist().isoformat() and d["series"][-1]["sanctioned"] == 1
    assert d["products"][0]["product"] == "HOME_LOAN" and d["products"][0]["approved"] == 1
    book = d["live"]["book"]
    assert book["loans"] == 1 and book["sanctioned"] == 1 and book["exposure"] > 0 and sum(book["grade_exposure"].values()) == book["exposure"]
    assert d["live"]["status_counts"]["SANCTIONED"] == 1


def test_previous_period_and_deltas(app, staff):
    c = app.state.container
    today = today_ist()
    with c.db.session() as s:
        s.add(MetricDaily(day=today - timedelta(days=10), metric="submitted", dim="ALL", value=4))   # previous 7-day window
        s.add(MetricDaily(day=today - timedelta(days=2), metric="submitted", dim="ALL", value=10))   # current
    d = staff.c.get("/api/v1/dashboard?days=7", headers=staff.headers).json()
    assert d["kpis"]["submitted"] == 10 and d["previous"]["submitted"] == 4 and d["deltas"]["submitted"] == 6
    assert d["period"]["previous_to"] == (today - timedelta(days=7)).isoformat()


def test_access_and_validation(borrower, staff):
    assert borrower.c.get("/api/v1/dashboard", headers=borrower.headers).status_code == 403
    assert staff.c.get("/api/v1/dashboard?days=12", headers=staff.headers).status_code == 422


def test_read_is_bounded_by_the_rollup(app, staff):
    c = app.state.container
    today = today_ist()
    metrics = ["submitted", "approved", "declined", "decided", "sanctioned", "offers_accepted", "approved_amount"] + [f"tat_b{i}" for i in range(15)]
    with c.db.session() as s:
        s.execute(MetricDaily.__table__.insert(), [
            {"day": today - timedelta(days=i), "metric": m, "dim": dim, "value": random.randint(0, 50)}
            for i in range(180) for m in metrics for dim in ("ALL", "HOME_LOAN", "LAP")])
    t = time.perf_counter()
    for _ in range(10):
        staff.c.get("/api/v1/dashboard?days=90", headers=staff.headers)
    assert (time.perf_counter() - t) / 10 < 0.1
