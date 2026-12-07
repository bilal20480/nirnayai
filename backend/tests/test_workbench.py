"""Feature 11 — underwriter workbench: SLA, EDF queue, allocation, escalation, queries, timeline."""

import time
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.time import IST, utcnow
from app.workbench import policy as WP
from app.workbench import sla as SLA
from app.workbench.models import WorkItem
from tests.conftest import Api
from tests.test_rules import facts as rule_facts

LAKH = 1_00_000


# ---------------------------------------------------------------- pure
@pytest.mark.parametrize("d,ok", [
    (date(2026, 12, 7), True),    # Monday
    (date(2026, 12, 13), False),  # Sunday
    (date(2026, 12, 5), True),    # 1st Saturday
    (date(2026, 12, 12), False),  # 2nd Saturday
    (date(2026, 12, 19), True),   # 3rd Saturday
    (date(2026, 12, 26), False),  # 4th Saturday
    (date(2026, 12, 25), False),  # Christmas
    (date(2027, 1, 26), False),   # Republic Day
])
def test_working_days(d, ok):
    assert SLA.is_working_day(d) is ok


def test_add_working_days_skips_weekends_and_holidays():
    assert SLA.add_working_days(datetime(2026, 12, 7, 10, tzinfo=IST), 5) == datetime(2026, 12, 14, 18, tzinfo=IST)
    # 21 Dec (Mon) + 5: 22, 23, 24, (25 holiday), (26 4th Sat), (27 Sun), 28, 29
    assert SLA.add_working_days(datetime(2026, 12, 21, 9, tzinfo=IST), 5) == datetime(2026, 12, 29, 18, tzinfo=IST)
    assert SLA.working_days_between(date(2026, 12, 7), date(2026, 12, 14)) == 5


def test_virtual_deadline_order_is_time_invariant():
    due = datetime(2026, 12, 14, 18, tzinfo=IST)
    ready = SLA.effective_due(due, SLA.boosts("READY_TO_DECIDE", fraud_high_open=False, amount_rupees=10 * LAKH, waiting_on_borrower=False))
    waiting = SLA.effective_due(due - timedelta(hours=20), SLA.boosts("WAITING_FOR_DATA", fraud_high_open=False, amount_rupees=10 * LAKH,
                                                                       waiting_on_borrower=True))
    fraud = SLA.effective_due(due, SLA.boosts("REFERRED", fraud_high_open=True, amount_rupees=200 * LAKH, waiting_on_borrower=False))
    assert fraud < ready < waiting  # fraud containment first; waiting on the borrower last despite an earlier SLA
    assert fraud == due - timedelta(hours=12 + 48 + 6)


# ---------------------------------------------------------------- helpers
def submit(api: Api) -> dict:
    """A submitted case with its own identity (no fraud links to the others), indexed by the relay."""
    from tests.test_fraud import case as unique_case
    c = unique_case(api)
    api.c.app.state.container.relay.run_once()
    return c


def queue(api: Api, view="team", **params):
    r = api.c.get("/api/v1/workbench/queue", params={"view": view, **params}, headers=api.headers)
    assert r.status_code == 200, r.text
    return r.json()


def as_(client, user, role) -> Api:
    return Api(client, user, role)


def item(app, case) -> WorkItem:
    with app.state.container.db.session() as s:
        return s.get(WorkItem, uuid.UUID(case["id"]))


def set_stage(app, case, monkeypatch, **facts):
    """Evaluate the rules on controlled facts, then let the workbench pick it up (as the events would)."""
    c = app.state.container
    monkeypatch.setattr(c.rules, "_gather", lambda app_id: rule_facts(**facts))
    c.rules.evaluate(uuid.UUID(case["id"]))
    c.workbench.refresh(uuid.UUID(case["id"]))
    monkeypatch.undo()


# ---------------------------------------------------------------- items, allocation, queue
def test_submission_opens_an_item_with_sla_and_auto_assigns_round_robin(app, borrower, staff):
    a, b = submit(borrower), submit(borrower)
    ia, ib = item(app, a), item(app, b)
    assert ia.open and ia.stage in ("NEW", "WAITING_FOR_DATA") and ia.required_level == 1
    assert ia.sla_due_at == SLA.add_working_days(ia.opened_at, WP.SLA_WORKING_DAYS)
    assert {ia.assignee, ib.assignee} == {"priya.uw", "rohan.uw"}  # least loaded first, then the other
    q = queue(staff, "team")
    assert [x["case_no"] for x in q["items"]] == sorted([a["case_no"], b["case_no"]], key=lambda c: next(i["effective_due"] for i in q["items"] if i["case_no"] == c))
    assert queue(as_(staff.c, "priya.uw", "underwriter"), "mine")["items"][0]["assignee"] == "priya.uw"
    assert borrower.c.get("/api/v1/workbench/queue", headers=borrower.headers).status_code == 403


def test_ready_case_jumps_the_queue(app, borrower, staff, monkeypatch):
    first, second = submit(borrower), submit(borrower)
    set_stage(app, second, monkeypatch, **{"loan__amount": 45 * LAKH})  # clean facts → READY_TO_DECIDE
    i2 = item(app, second)
    assert i2.stage == "READY_TO_DECIDE" and i2.boosts == {"READY_TO_DECIDE": 24}
    order = [x["case_no"] for x in queue(staff, "team")["items"]]
    assert order.index(second["case_no"]) < order.index(first["case_no"])
    ready = queue(staff, "ready")["items"]
    assert [x["case_no"] for x in ready] == [second["case_no"]] and ready[0]["boosts"][0]["label"] == "ready to decide"


def test_keyset_pages_cover_everything_once(borrower, staff):
    for _ in range(5):
        submit(borrower)
    full = [x["application_id"] for x in queue(staff, "team", limit=100)["items"]]
    seen, cursor = [], None
    while True:
        page = queue(staff, "team", limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [x["application_id"] for x in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == full and len(set(seen)) == len(seen) >= 5


def test_claim_release_reassign_permissions(app, client, borrower):
    app.state.container.workbench.auto_assign = False
    case = submit(borrower)
    uw, other, cm = as_(client, "priya.uw", "underwriter"), as_(client, "rohan.uw", "underwriter"), as_(client, "cm.anita", "credit_manager")
    url = f"/api/v1/applications/{case['id']}/assign"
    assert queue(uw, "unassigned")["items"][0]["case_no"] == case["case_no"]
    assert uw.c.post(url, json={"assignee": "rohan.uw"}, headers=uw.headers).status_code == 403  # cannot push work onto others
    r = uw.c.post(url, json={"assignee": "priya.uw"}, headers=uw.headers)
    assert r.status_code == 200 and r.json()["assignee"] == "priya.uw"
    assert other.c.post(url, json={"assignee": None}, headers=other.headers).status_code == 403  # not theirs to release
    r = cm.c.post(url, json={"assignee": "rohan.uw"}, headers=cm.headers)
    assert r.status_code == 200 and r.json()["assignee"] == "rohan.uw"
    tl = [e["text"] for e in uw.c.get(f"/api/v1/applications/{case['id']}/timeline", headers=uw.headers).json() if e["kind"] == "WORK"]
    assert "Claimed by priya.uw" in tl and "Reassigned from priya.uw to rohan.uw" in tl


def test_case_needing_more_authority_is_escalated(app, client, borrower, monkeypatch):
    case = submit(borrower)
    assert item(app, case).assignee in ("priya.uw", "rohan.uw")
    set_stage(app, case, monkeypatch, **{"loan__amount": 45 * LAKH, "documents__pending": 2})  # REFER → needs level 2
    i = item(app, case)
    assert i.stage == "REFERRED" and i.required_level == 2 and i.assignee == "cm.anita"
    uw = as_(client, "priya.uw", "underwriter")
    r = uw.c.post(f"/api/v1/applications/{case['id']}/assign", json={"assignee": "priya.uw"}, headers=uw.headers)
    assert r.status_code == 403 and "level 2" in r.json()["detail"]


def test_capacity_full_leaves_work_unassigned(app, client, borrower):
    admin = as_(client, "head.ravi", "admin")
    for uid in ("priya.uw", "rohan.uw", "cm.anita", "head.ravi"):
        assert admin.c.patch(f"/api/v1/workbench/team/{uid}", json={"capacity": 0}, headers=admin.headers).status_code == 200
    assert as_(client, "priya.uw", "underwriter").c.patch("/api/v1/workbench/team/priya.uw", json={"capacity": 5},
                                                          headers={"X-User-Id": "priya.uw", "X-User-Role": "underwriter"}).status_code == 403
    case = submit(borrower)
    assert item(app, case).assignee is None
    team = {m["user_id"]: m for m in admin.c.get("/api/v1/workbench/team", headers=admin.headers).json()}
    assert team["cm.anita"]["level"] == 2 and team["priya.uw"]["capacity"] == 0


# ---------------------------------------------------------------- queries pause the SLA
def test_borrower_query_pauses_and_resumes_sla(app, client, borrower, staff):
    case = submit(borrower)
    before = item(app, case).sla_due_at
    r = staff.c.post(f"/api/v1/applications/{case['id']}/tasks", json={"kind": "QUERY", "title": "Explain the ₹2 lakh credit on 3 Oct",
                     "detail": "Upload a letter from the payer."}, headers=staff.headers)
    assert r.status_code == 201, r.text
    qid = r.json()["id"]
    staff.c.post(f"/api/v1/applications/{case['id']}/tasks", json={"kind": "TASK", "title": "Call the employer HR desk"}, headers=staff.headers)
    i = item(app, case)
    assert i.sla_paused_at is not None and i.waiting_on_borrower and i.boosts.get("WAITING_ON_BORROWER") == -72
    assert queue(staff, "waiting")["items"][0]["case_no"] == case["case_no"]
    mine = borrower.c.get(f"/api/v1/applications/{case['id']}/tasks", headers=borrower.headers).json()
    assert [t["kind"] for t in mine] == ["QUERY"] and "created_by" not in mine[0]  # internal tasks and staff fields hidden
    assert Api(client, "someone-else").c.get(f"/api/v1/applications/{case['id']}/tasks", headers={"X-User-Id": "someone-else"}).status_code == 404
    assert staff.c.post(f"/api/v1/tasks/{qid}/respond", json={"text": "staff reply"}, headers=staff.headers).status_code == 403
    with app.state.container.db.session() as s:  # pretend the query sat for 30 hours
        s.get(WorkItem, uuid.UUID(case["id"])).sla_paused_at = utcnow() - timedelta(hours=30)
    r = borrower.c.post(f"/api/v1/tasks/{qid}/respond", json={"text": "It was my father's gift; letter uploaded."}, headers=borrower.headers)
    assert r.status_code == 200 and r.json()["status"] == "RESPONDED"
    assert borrower.c.post(f"/api/v1/tasks/{qid}/respond", json={"text": "again"}, headers=borrower.headers).status_code == 409
    i = item(app, case)
    assert i.sla_paused_at is None and not i.waiting_on_borrower and i.sla_paused_seconds >= 30 * 3600
    assert i.sla_due_at - before >= timedelta(hours=30)
    actions = staff.c.get(f"/api/v1/applications/{case['id']}/workbench", headers=staff.headers).json()["next_actions"]
    assert any(a.startswith("Review the borrower's reply") for a in actions)
    assert staff.c.post(f"/api/v1/tasks/{qid}/close", json={"note": "Gift letter accepted"}, headers=staff.headers).json()["status"] == "DONE"


def test_notes_timeline_and_readiness(app, borrower, staff):
    case = submit(borrower)
    assert staff.c.post(f"/api/v1/applications/{case['id']}/notes", json={"text": "Spoke to the applicant; salary hike due in April."},
                        headers=staff.headers).status_code == 201
    assert borrower.c.post(f"/api/v1/applications/{case['id']}/notes", json={"text": "hi"}, headers=borrower.headers).status_code == 403
    tl = staff.c.get(f"/api/v1/applications/{case['id']}/timeline", headers=staff.headers).json()
    kinds = [e["kind"] for e in tl]
    assert {"STATUS", "WORK", "NOTE"} <= set(kinds)
    assert [e["at"] for e in tl] == sorted(e["at"] for e in tl)  # merged in time order
    wb = staff.c.get(f"/api/v1/applications/{case['id']}/workbench", headers=staff.headers).json()
    assert wb["total"] == 10 and wb["done"] < 10 and "Pull the credit report" in wb["next_actions"]
    assert wb["item"]["assignee"] in ("priya.uw", "rohan.uw")


def test_decision_closes_the_item_and_records_sla(app, client, borrower, monkeypatch):
    case = submit(borrower)
    c = app.state.container
    monkeypatch.setattr(c.rules, "_gather", lambda app_id: rule_facts(loan__amount=45 * LAKH))
    uw = as_(client, "priya.uw", "underwriter")
    v = uw.c.get(f"/api/v1/applications/{case['id']}/decision", headers=uw.headers).json()
    r = uw.c.post(f"/api/v1/applications/{case['id']}/decision/decline", json={"evaluation_id": v["evaluation_id"],
                  "note": "Judgement decline for the test of the workbench."}, headers=uw.headers)
    assert r.status_code == 200, r.text
    c.relay.run_once()
    c.relay.run_once()
    i = item(app, case)
    assert not i.open and i.app_status == "DECLINED" and i.sla_met is True
    summary = uw.c.get("/api/v1/workbench/summary", headers=uw.headers).json()
    assert summary["closed"] >= 1 and summary["sla_met"] >= 1


def test_queue_is_index_bound(app, borrower, staff):
    case = submit(borrower)
    db = app.state.container.db
    now = utcnow()
    with db.session() as s:
        base = s.get(WorkItem, uuid.UUID(case["id"]))
        app_id = base.application_id
    # many open items need many applications; reuse one by copying rows under fresh application ids is not
    # possible (FK), so measure the query on the real rows plus 2,000 closed rows that the index must skip
    from app.intake.models import Application
    with db.session() as s:
        src = s.get(Application, app_id)
        for i in range(2000):
            a = Application(case_no=f"T-{i:06d}", owner_id="load", channel=src.channel, product=src.product, purpose=src.purpose, status="DECLINED",
                            version=1, property={})
            s.add(a)
            s.flush()
            s.add(WorkItem(application_id=a.id, case_no=a.case_no, product=a.product, app_status="DECLINED", stage="NEW", sla_due_at=now,
                           effective_due=now - timedelta(days=i % 30), open=False, opened_at=now))
    t = time.perf_counter()
    for _ in range(20):
        page = queue(staff, "team", limit=25)
    assert (time.perf_counter() - t) / 20 < 0.05
    assert all(x["open"] for x in page["items"])
