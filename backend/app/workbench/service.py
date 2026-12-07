"""Underwriter workbench: event-maintained work items, EDF queue, least-loaded allocation,
SLA in working days with borrower-pause, queries/tasks, notes, merged timeline, readiness (docs/11).

Every read here uses stored snapshots of earlier features; nothing is recomputed.
"""

from __future__ import annotations

import heapq
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select

from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.pagination import decode_cursor, encode_cursor
from app.core.time import utcnow
from app.decision import engine as DE
from app.decision.models import CreditDecision, DecisionSignoff
from app.events.outbox import emit
from app.fraud.models import FraudReview
from app.intake.models import Application, StatusHistory
from app.rules.models import DeviationApproval, RuleEvaluation
from app.workbench import policy as WP
from app.workbench import sla as SLA
from app.workbench.models import CaseNote, StaffMember, WorkEvent, WorkItem, WorkTask

TRIGGERS = ("application.submitted", "application.in_processing", "application.on_hold", "application.approved", "application.declined",
            "application.withdrawn", "application.expired", "rules.evaluated", "fraud.assessed", "fraud.confirmed",
            "decision.first_signature", "decision.approved", "decision.declined")

ACTION_FOR_FACT = (  # (fact prefix, next action) — first match wins
    ("kyc.", "Complete KYC for every applicant"),
    ("bureau.", "Pull the credit report"),
    ("documents.", "Get the checklist documents verified"),
    ("property.", "Complete the property valuation"),
    ("eligibility.", "Fetch bank statements so income can be assessed"),
    ("risk.", "Risk score is waiting for the credit report"),
    ("fraud.", "Fraud check pending"),
)

REFER_ACTION = {  # referrals that are really data gaps map onto the same action as the missing fact
    "KYC_INCOMPLETE": "Complete KYC for every applicant", "BUREAU_PULLED": "Pull the credit report",
    "VALUATION_PENDING": "Complete the property valuation", "DOCUMENTS_PENDING": "Get the checklist documents verified",
    "INCOME_EVIDENCE_WEAK": "Fetch bank statements so income can be assessed",
}


def _staff_level(p: Principal) -> int:
    return WP.ROLE_LEVEL.get(p.role.value, 0)


class WorkbenchService:
    def __init__(self, db: Database, *, sla_days: int = WP.SLA_WORKING_DAYS, auto_assign: bool = True) -> None:
        self.db, self.sla_days, self.auto_assign = db, sla_days, auto_assign
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    def ensure_roster(self) -> None:
        with self.db.session() as s:
            have = set(s.scalars(select(StaffMember.user_id)))
            for uid, name, role, level, cap in WP.ROSTER:
                if uid not in have:
                    s.add(StaffMember(user_id=uid, name=name, role=role, level=level, capacity=cap))

    def backfill(self) -> int:
        """Open cases with no work item yet (e.g. submitted before this feature): an anti-join, then one refresh each."""
        with self.db.session() as s:
            ids = s.scalars(select(Application.id).outerjoin(WorkItem, WorkItem.application_id == Application.id)
                            .where(Application.status.in_(WP.OPEN_STATUSES), WorkItem.application_id.is_(None))).all()
        for i in ids:
            self.refresh(i)
        return len(ids)

    # ------------------------------------------------------------------ refresh (event-driven, O(1) per case)
    def refresh(self, app_id: uuid.UUID) -> WorkItem | None:
        with self.db.session() as s:
            return self._refresh(s, app_id)

    def _refresh(self, s, app_id: uuid.UUID) -> WorkItem | None:
        app = s.get(Application, app_id)
        if app is None:
            return None
        item = s.get(WorkItem, app_id)
        now = utcnow()
        if app.status not in WP.OPEN_STATUSES:
            if item is not None and item.open:
                item.open, item.closed_at, item.app_status, item.updated_at = False, now, app.status, now
                item.sla_met = now <= self._due_now(item, now)
                s.add(WorkEvent(application_id=app_id, kind="CLOSED", actor="system", detail={"status": app.status, "sla_met": item.sla_met}))
            return item
        if item is None:
            start = app.submitted_at or now
            due = SLA.add_working_days(start, self.sla_days)
            item = WorkItem(application_id=app_id, case_no=app.case_no, product=app.product, app_status=app.status, stage="NEW",
                            sla_due_at=due, effective_due=due, opened_at=start)
            s.add(item)
            s.add(WorkEvent(application_id=app_id, kind="OPENED", actor="system", detail={"sla_due_at": due.isoformat()}))
        ev = s.scalar(select(RuleEvaluation).where(RuleEvaluation.application_id == app_id).order_by(RuleEvaluation.created_at.desc()).limit(1))
        f = ev.facts if ev else {}
        rec = None
        if ev is not None:
            elig = {"offer": (f.get("eligibility.offer") or 0) * 100, "rate_pa": "8.75", "tenure_months": f.get("loan.tenure_months") or 240}
            rec = DE.recommend(ev.outcome, f, elig)
        signed = ev is not None and s.scalar(select(DecisionSignoff.id).where(DecisionSignoff.application_id == app_id,
                                                                              DecisionSignoff.evaluation_id == ev.id).limit(1)) is not None
        waiting = s.scalar(select(WorkTask.id).where(WorkTask.application_id == app_id, WorkTask.kind == "QUERY", WorkTask.status == "OPEN").limit(1)) is not None
        if app.status == "ON_HOLD":
            stage = "ON_HOLD"
        elif ev is None:
            stage = "NEW"
        elif signed:
            stage = "AWAITING_SIGNATURE"
        elif rec["recommendation"] == "INCOMPLETE":
            stage = "WAITING_FOR_DATA"
        elif rec["recommendation"] == "PENDING_DEVIATIONS":
            stage = "DEVIATIONS"
        elif rec["recommendation"] == "REFER":
            stage = "REFERRED"
        else:
            stage = "READY_TO_DECIDE"
        amount_rupees = (app.amount_paise or 0) // 100
        b = SLA.boosts(stage, fraud_high_open=f.get("fraud.band") == "HIGH" and f.get("fraud.review") in ("OPEN", "REOPENED"),
                       amount_rupees=amount_rupees, waiting_on_borrower=waiting)
        item.case_no, item.borrower_name, item.product, item.amount_paise, item.app_status = app.case_no, app.primary_name, app.product, app.amount_paise or 0, app.status
        item.stage, item.waiting_on_borrower, item.boosts = stage, waiting, b
        item.rules_result, item.recommendation = (ev.result if ev else None), (rec["recommendation"] if rec else None)
        item.risk_grade, item.fraud_band = f.get("risk.grade"), f.get("fraud.band")
        # until the case is actually referred / has deviations / is ready, only the matrix level applies:
        # a "pull the credit report" referral on a fresh case must not escalate it before data arrives
        if rec is None:
            level = 1
        elif stage in ("REFERRED", "DEVIATIONS", "READY_TO_DECIDE", "AWAITING_SIGNATURE"):
            level = rec["required_level"] or rec["levels"]["matrix"] or 3
        else:  # grade is provisional until the credit report is in: route on the amount alone
            level = DE.matrix_level(amount_rupees, "A1") or 1
        item.required_level = max(1, min(3, level))
        item.effective_due = SLA.effective_due(item.sla_due_at, b)
        item.open, item.updated_at = True, now
        s.flush()
        if self.auto_assign and stage != "ON_HOLD":
            if item.assignee is None:
                self._allocate(s, item, "ASSIGNED")
            else:
                level = s.scalar(select(StaffMember.level).where(StaffMember.user_id == item.assignee))
                if level is not None and level < item.required_level:
                    self._allocate(s, item, "ESCALATED")  # the case now needs more authority than its owner has
        return item

    def _due_now(self, item: WorkItem, now: datetime) -> datetime:
        """SLA due including any pause still running."""
        return item.sla_due_at + (now - item.sla_paused_at if item.sla_paused_at else timedelta(0))

    # ------------------------------------------------------------------ allocation: min-heap of utilisation
    def _loads(self, s) -> dict[str, int]:
        return dict(s.execute(select(WorkItem.assignee, func.count()).where(WorkItem.open.is_(True), WorkItem.assignee.is_not(None))
                              .group_by(WorkItem.assignee)).all())

    def _allocate(self, s, item: WorkItem, kind: str) -> str | None:
        loads = self._loads(s)
        heap = []
        epoch = datetime(1970, 1, 1, tzinfo=utcnow().tzinfo)
        for m in s.scalars(select(StaffMember).where(StaffMember.active.is_(True), StaffMember.level >= item.required_level)):
            load = loads.get(m.user_id, 0) - (1 if m.user_id == item.assignee else 0)
            if load < m.capacity and m.user_id != item.assignee:
                # lowest competent authority first (keeps seniors free for cases only they can sanction),
                # then lowest utilisation, then least recently assigned (round robin)
                heapq.heappush(heap, (m.level, load / m.capacity, m.last_assigned_at or epoch, m.user_id))
        if not heap:
            if kind == "ESCALATED":
                previous, item.assignee, item.assigned_at = item.assignee, None, None
                s.add(WorkEvent(application_id=item.application_id, kind="ESCALATED", actor="system",
                                detail={"from": previous, "to": None, "required_level": item.required_level}))
            return None
        *_key, who = heapq.heappop(heap)
        previous = item.assignee
        now = utcnow()
        item.assignee, item.assigned_at = who, now
        s.get(StaffMember, who).last_assigned_at = now
        s.add(WorkEvent(application_id=item.application_id, kind=kind, actor="system",
                        detail={"from": previous, "to": who, "required_level": item.required_level}))
        return who

    # ------------------------------------------------------------------ assignment by people
    def _item(self, s, app_id: uuid.UUID) -> WorkItem:
        item = s.get(WorkItem, app_id)
        if item is None:
            item = self._refresh(s, app_id)
        if item is None or not item.open:
            raise Conflict("This application is not in the workbench (not submitted, or already decided).")
        return item

    def assign(self, p: Principal, app_id: uuid.UUID, assignee: str | None) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        with self.db.session() as s:
            item = self._item(s, app_id)
            target = assignee
            if target is not None and target != p.user_id and _staff_level(p) < WP.REASSIGN_LEVEL:
                raise Forbidden("Only a credit manager or above can assign cases to someone else.")
            if target is None and item.assignee not in (p.user_id, None) and _staff_level(p) < WP.REASSIGN_LEVEL:
                raise Forbidden("You can only release cases assigned to you.")
            if target is not None:
                m = s.get(StaffMember, target)
                level = m.level if m else (_staff_level(p) if target == p.user_id else 0)
                if m is not None and not m.active:
                    raise Conflict(f"{target} is not active.")
                if level < item.required_level:
                    raise Forbidden(f"This case needs authority level {item.required_level}; {target} has level {level}.")
            kind = "CLAIMED" if target == p.user_id else ("RELEASED" if target is None else "REASSIGNED")
            previous = item.assignee
            item.assignee, item.assigned_at = target, (utcnow() if target else None)
            s.add(WorkEvent(application_id=app_id, kind=kind, actor=p.user_id, detail={"from": previous, "to": target}))
            return self._item_view(item, utcnow())

    # ------------------------------------------------------------------ queue
    def queue(self, p: Principal, view: str, cursor: str | None, limit: int = 25) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        if view not in WP.VIEWS:
            raise Unprocessable(f"view must be one of {', '.join(WP.VIEWS)}.")
        now = utcnow()
        q = select(WorkItem).where(WorkItem.open.is_(True))
        q = {"mine": q.where(WorkItem.assignee == p.user_id), "unassigned": q.where(WorkItem.assignee.is_(None)), "team": q,
             "ready": q.where(WorkItem.stage.in_(("READY_TO_DECIDE", "AWAITING_SIGNATURE"))),
             "overdue": q.where(WorkItem.sla_due_at < now, WorkItem.sla_paused_at.is_(None)),
             "waiting": q.where(WorkItem.waiting_on_borrower.is_(True))}[view]
        if cursor:
            ts, last = decode_cursor(cursor)
            q = q.where(or_(WorkItem.effective_due > ts, and_(WorkItem.effective_due == ts, WorkItem.application_id > last)))
        with self.db.session() as s:
            rows = s.scalars(q.order_by(WorkItem.effective_due, WorkItem.application_id).limit(limit + 1)).all()
            more = len(rows) > limit
            page = rows[:limit]
            return {"view": view, "items": [self._item_view(r, now) for r in page],
                    "next_cursor": encode_cursor(page[-1].effective_due, page[-1].application_id) if more and page else None}

    def summary(self, p: Principal) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        now = utcnow()
        with self.db.session() as s:
            base = select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True))
            mine = base.where(WorkItem.assignee == p.user_id)
            counts = {
                "mine": s.scalar(mine), "unassigned": s.scalar(base.where(WorkItem.assignee.is_(None))), "team": s.scalar(base),
                "ready": s.scalar(base.where(WorkItem.stage.in_(("READY_TO_DECIDE", "AWAITING_SIGNATURE")))),
                "overdue": s.scalar(base.where(WorkItem.sla_due_at < now, WorkItem.sla_paused_at.is_(None))),
                "waiting": s.scalar(base.where(WorkItem.waiting_on_borrower.is_(True))),
                "my_overdue": s.scalar(mine.where(WorkItem.sla_due_at < now, WorkItem.sla_paused_at.is_(None))),
            }
            stages = dict(s.execute(select(WorkItem.stage, func.count()).where(WorkItem.open.is_(True), WorkItem.assignee == p.user_id)
                                    .group_by(WorkItem.stage)).all())
            done = select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(False), WorkItem.sla_met.is_not(None))
            return {"counts": counts, "my_stages": stages, "closed": s.scalar(done), "sla_met": s.scalar(done.where(WorkItem.sla_met.is_(True))),
                    "policy_version": WP.POLICY_VERSION}

    def team(self, p: Principal) -> list[dict[str, Any]]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        with self.db.session() as s:
            loads = self._loads(s)
            return [{"user_id": m.user_id, "name": m.name, "role": m.role, "level": m.level, "capacity": m.capacity, "active": m.active,
                     "open": loads.get(m.user_id, 0)} for m in s.scalars(select(StaffMember).order_by(StaffMember.level, StaffMember.user_id))]

    def update_member(self, p: Principal, user_id: str, active: bool | None, capacity: int | None) -> dict[str, Any]:
        if p.role.value != "admin":
            raise Forbidden("Only an administrator can change the roster.")
        with self.db.session() as s:
            m = s.get(StaffMember, user_id)
            if m is None:
                raise NotFound("Staff member not found.")
            if active is not None:
                m.active = active
            if capacity is not None:
                m.capacity = capacity
            return {"user_id": m.user_id, "active": m.active, "capacity": m.capacity}

    @staticmethod
    def _item_view(i: WorkItem, now: datetime) -> dict[str, Any]:
        due = i.sla_due_at + (now - i.sla_paused_at if i.sla_paused_at else timedelta(0))
        return {"application_id": str(i.application_id), "case_no": i.case_no, "borrower_name": i.borrower_name, "product": i.product,
                "amount": i.amount_paise, "status": i.app_status, "stage": i.stage, "waiting_on_borrower": i.waiting_on_borrower,
                "rules_result": i.rules_result, "recommendation": i.recommendation, "risk_grade": i.risk_grade, "fraud_band": i.fraud_band,
                "required_level": i.required_level, "assignee": i.assignee, "assigned_at": i.assigned_at.isoformat() if i.assigned_at else None,
                "sla_due_at": due.isoformat(), "sla_paused": i.sla_paused_at is not None, "overdue": i.open and i.sla_paused_at is None and due < now,
                "hours_left": round((due - now).total_seconds() / 3600, 1), "effective_due": i.effective_due.isoformat(),
                "boosts": [{"code": k, "hours": v, "label": WP.BOOST_LABEL[k]} for k, v in i.boosts.items()],
                "open": i.open, "sla_met": i.sla_met}

    # ------------------------------------------------------------------ case view: readiness and next actions
    def case(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        now = utcnow()
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            item = s.get(WorkItem, app_id) or (self._refresh(s, app_id) if app.status in WP.OPEN_STATUSES else None)
            ev = s.scalar(select(RuleEvaluation).where(RuleEvaluation.application_id == app_id).order_by(RuleEvaluation.created_at.desc()).limit(1))
            dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app_id))
            tasks = s.scalars(select(WorkTask).where(WorkTask.application_id == app_id, WorkTask.status.in_(("OPEN", "RESPONDED")))).all()
            f = ev.facts if ev else {}
            check = [
                ("KYC", f.get("kyc.all_verified") is True),
                ("Documents verified", f.get("documents.pending") == 0),
                ("Bank data and income", f.get("eligibility.income_confidence") in ("HIGH", "MEDIUM")),
                ("Credit report", f.get("bureau.hit") is not None),
                ("Property valuation", f.get("property.valuation_stage") == "DONE"),
                ("Eligibility", f.get("eligibility.outcome") in ("ELIGIBLE", "PARTIAL")),
                ("Risk score", f.get("risk.grade") is not None),
                ("Fraud check", f.get("fraud.band") == "LOW" or f.get("fraud.review") in ("CLEARED",)),
                ("Policy rules complete", ev is not None and ev.result != "INCOMPLETE"),
                ("Decision", dec is not None),
            ]
            actions: list[str] = []
            if dec is None and ev is not None:
                o = ev.outcome
                for pnd in o.get("pending", []):
                    miss = pnd.get("missing") or []
                    act = next((a for pre, a in ACTION_FOR_FACT if any(m.startswith(pre) for m in miss)), f"Provide {', '.join(miss)}")
                    if act not in actions:
                        actions.append(act)
                for r in o.get("refers", []):
                    act = REFER_ACTION.get(r["code"], f"Resolve referral: {r['title']}")
                    if act not in actions:
                        actions.append(act)
                for d in o.get("deviations", []):
                    if "approval" not in d:
                        actions.append(f"Approve deviation: {d['title']} ({d['authority'].replace('_', ' ').lower()})")
                if item is not None and item.stage == "READY_TO_DECIDE":
                    actions.append("Decide the application")
                if item is not None and item.stage == "AWAITING_SIGNATURE":
                    actions.append("Second committee signature needed")
            urgent = []  # a reply or an overdue follow-up is the officer's move: put it first
            for t in tasks:
                if t.status == "RESPONDED":
                    urgent.append(f"Review the borrower's reply: {t.title}")
                elif t.due_at is not None and t.due_at < now:
                    urgent.append(f"Follow up (overdue): {t.title}")
            actions = urgent + actions
            return {"application_id": str(app_id), "case_no": app.case_no, "status": app.status,
                    "item": self._item_view(item, now) if item else None,
                    "checklist": [{"label": k, "done": v} for k, v in check], "done": sum(1 for _, v in check if v), "total": len(check),
                    "next_actions": actions[:12], "open_tasks": len(tasks), "your_level": _staff_level(p)}

    # ------------------------------------------------------------------ tasks and borrower queries
    def _app_for(self, s, p: Principal, app_id: uuid.UUID) -> Application:
        app = s.get(Application, app_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Application not found.")
        return app

    def _pause(self, s, app_id: uuid.UUID, actor: str) -> None:
        item = s.get(WorkItem, app_id)
        if item is not None and item.open and item.sla_paused_at is None:
            item.sla_paused_at = utcnow()
            s.add(WorkEvent(application_id=app_id, kind="SLA_PAUSED", actor=actor, detail={}))

    def _resume_if_clear(self, s, app_id: uuid.UUID, actor: str) -> None:
        s.flush()
        still = s.scalar(select(WorkTask.id).where(WorkTask.application_id == app_id, WorkTask.kind == "QUERY", WorkTask.status == "OPEN").limit(1))
        item = s.get(WorkItem, app_id)
        if still is None and item is not None and item.sla_paused_at is not None:
            paused = utcnow() - item.sla_paused_at
            item.sla_due_at += paused
            item.sla_paused_seconds += int(paused.total_seconds())
            item.sla_paused_at = None
            s.add(WorkEvent(application_id=app_id, kind="SLA_RESUMED", actor=actor, detail={"paused_seconds": int(paused.total_seconds())}))

    def create_task(self, p: Principal, app_id: uuid.UUID, kind: str, title: str, detail: str | None, due_days: int | None, assignee: str | None) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only staff can raise queries and tasks.")
        if kind not in WP.TASK_KINDS:
            raise Unprocessable("kind must be QUERY or TASK.")
        if len((title or "").strip()) < 5:
            raise Unprocessable("Give the query or task a title (at least 5 characters).")
        with self.db.session() as s:
            app = self._app_for(s, p, app_id)
            if app.status not in WP.OPEN_STATUSES:
                raise Conflict("Queries and tasks can only be raised on applications under review.")
            days = due_days if due_days is not None else WP.QUERY_DUE_DAYS
            t = WorkTask(application_id=app_id, kind=kind, title=title.strip()[:200], detail=(detail or "").strip()[:4000] or None, status="OPEN",
                         assignee=assignee if kind == "TASK" else app.owner_id, due_at=SLA.add_working_days(utcnow(), days), created_by=p.user_id)
            s.add(t)
            if kind == "QUERY":
                self._pause(s, app_id, p.user_id)
                emit(s, "workbench.query_raised", app_id, {"application_id": str(app_id), "task_id": str(t.id)})
            s.flush()
            self._refresh(s, app_id)
            return self._task_view(t, True)

    def tasks(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        with self.db.session() as s:
            self._app_for(s, p, app_id)
            q = select(WorkTask).where(WorkTask.application_id == app_id)
            if not p.is_staff:
                q = q.where(WorkTask.kind == "QUERY")
            return [self._task_view(t, p.is_staff) for t in s.scalars(q.order_by(WorkTask.created_at.desc()))]

    def respond(self, p: Principal, task_id: uuid.UUID, response: str) -> dict[str, Any]:
        if len((response or "").strip()) < 2:
            raise Unprocessable("Write a reply.")
        with self.db.session() as s:
            t = s.get(WorkTask, task_id)
            if t is None:
                raise NotFound("Query not found.")
            app = self._app_for(s, p, t.application_id)
            if p.is_staff or app.owner_id != p.user_id or t.kind != "QUERY":
                raise Forbidden("Only the applicant can reply to a query.")
            if t.status != "OPEN":
                raise Conflict("This query has already been answered or closed.")
            t.status, t.response, t.responded_by, t.responded_at = "RESPONDED", response.strip()[:4000], p.user_id, utcnow()
            emit(s, "workbench.query_answered", t.application_id, {"application_id": str(t.application_id), "task_id": str(t.id)})
            self._resume_if_clear(s, t.application_id, p.user_id)
            self._refresh(s, t.application_id)
            return self._task_view(t, False)

    def close_task(self, p: Principal, task_id: uuid.UUID, note: str | None, cancel: bool = False) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only staff can close queries and tasks.")
        with self.db.session() as s:
            t = s.get(WorkTask, task_id)
            if t is None:
                raise NotFound("Task not found.")
            if t.status in ("DONE", "CANCELLED"):
                raise Conflict("Already closed.")
            t.status, t.closed_by, t.closed_at, t.close_note = ("CANCELLED" if cancel else "DONE"), p.user_id, utcnow(), (note or "").strip()[:500] or None
            self._resume_if_clear(s, t.application_id, p.user_id)
            self._refresh(s, t.application_id)
            return self._task_view(t, True)

    @staticmethod
    def _task_view(t: WorkTask, staff: bool) -> dict[str, Any]:
        out = {"id": str(t.id), "kind": t.kind, "title": t.title, "detail": t.detail, "status": t.status, "created_at": t.created_at.isoformat(),
               "due_at": t.due_at.isoformat() if t.due_at else None, "response": t.response,
               "responded_at": t.responded_at.isoformat() if t.responded_at else None, "closed_at": t.closed_at.isoformat() if t.closed_at else None}
        if staff:
            out.update({"assignee": t.assignee, "created_by": t.created_by, "closed_by": t.closed_by, "close_note": t.close_note})
        return out

    # ------------------------------------------------------------------ notes and timeline
    def add_note(self, p: Principal, app_id: uuid.UUID, text: str) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        if len((text or "").strip()) < 3:
            raise Unprocessable("Write a note.")
        with self.db.session() as s:
            self._app_for(s, p, app_id)
            n = CaseNote(application_id=app_id, author=p.user_id, text=text.strip()[:4000])
            s.add(n)
            s.flush()
            return {"id": str(n.id), "author": n.author, "text": n.text, "created_at": n.created_at.isoformat()}

    def timeline(self, p: Principal, app_id: uuid.UUID, limit: int = 300) -> list[dict[str, Any]]:
        """k-way merge of per-source streams already sorted by time: O(N log k)."""
        if not p.is_staff:
            raise Forbidden("Staff only.")
        with self.db.session() as s:
            self._app_for(s, p, app_id)

            def rows(model, order=None):
                return s.scalars(select(model).where(model.application_id == app_id).order_by(order if order is not None else model.created_at)).all()
            streams = [
                [(h.created_at, "STATUS", h.actor_id, f"{(h.from_status or 'new').replace('_', ' ').lower()} → {h.to_status.replace('_', ' ').lower()}"
                  + (f": {h.reason}" if h.reason else "")) for h in rows(StatusHistory)],
                [(e.created_at, "WORK", e.actor, _work_text(e)) for e in rows(WorkEvent)],
                [(n.created_at, "NOTE", n.author, n.text) for n in rows(CaseNote)],
                [(r.created_at, "FRAUD_REVIEW", r.reviewer, f"Fraud review {r.decision.lower()}: {r.note}") for r in rows(FraudReview)],
                [(d.created_at, "DEVIATION", d.approved_by, f"Deviation {d.rule_code} approved: {d.note}") for d in rows(DeviationApproval)],
                [(d.created_at, "DECISION", ", ".join(x["by"] for x in d.decided_by), f"{d.outcome.lower()} ({d.channel.lower()}, {d.authority.replace('_', ' ').lower()})")
                 for d in rows(CreditDecision)],
                sorted(ev for t in rows(WorkTask) for ev in _task_events(t)),
            ]
            merged = heapq.merge(*streams, key=lambda x: x[0])
            out = [{"at": at.isoformat(), "kind": kind, "actor": actor, "text": text} for at, kind, actor, text in merged]
            return out[-limit:]

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        for app_id in dirty:
            try:
                self.refresh(uuid.UUID(app_id))
            except (ValueError, NotFound):
                pass
        return len(dirty)


def _work_text(e: WorkEvent) -> str:
    d = e.detail or {}
    return {"OPENED": f"Opened in the workbench, SLA due {d.get('sla_due_at', '')[:16].replace('T', ' ')}",
            "ASSIGNED": f"Assigned to {d.get('to')}", "CLAIMED": f"Claimed by {d.get('to')}", "RELEASED": f"Released by {e.actor}",
            "REASSIGNED": f"Reassigned from {d.get('from') or 'nobody'} to {d.get('to')}",
            "ESCALATED": f"Escalated to {d.get('to') or 'the unassigned pool'} (needs level {d.get('required_level')})",
            "SLA_PAUSED": "SLA clock paused: waiting on the borrower", "SLA_RESUMED": f"SLA clock resumed after {round(d.get('paused_seconds', 0) / 3600, 1)} h",
            "CLOSED": f"Closed ({str(d.get('status', '')).lower()}), SLA {'met' if d.get('sla_met') else 'missed'}"}.get(e.kind, e.kind)


def _task_events(t: WorkTask):
    label = "Query to borrower" if t.kind == "QUERY" else "Task"
    yield (t.created_at, t.kind, t.created_by, f"{label} raised: {t.title}")
    if t.responded_at:
        yield (t.responded_at, t.kind, t.responded_by or "", f"Borrower replied: {t.response}")
    if t.closed_at:
        yield (t.closed_at, t.kind, t.closed_by or "", f"{label} {t.status.lower()}: {t.title}" + (f" ({t.close_note})" if t.close_note else ""))
