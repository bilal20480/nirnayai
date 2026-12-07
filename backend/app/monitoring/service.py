"""Monitoring cycle: run the monitors, reconcile alerts (raise / refresh / auto-resolve), keep a run log;
alert lifecycle; single-loan re-check on data events (docs/15)."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from sqlalchemy import func, select

from app.connectors.models import CreditReport
from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.events.outbox import emit
from app.intake.models import Application
from app.monitoring import checks as CK
from app.monitoring import policy as MP
from app.monitoring.models import MonitoringAlert, MonitoringRun
from app.risk.service import RiskService
from app.workbench.models import CaseNote

SEV_RANK = {"AMBER": 1, "RED": 2}


class MonitoringService:
    def __init__(self, db: Database, risk: RiskService, env: str = "dev") -> None:
        self.db, self.risk, self.env = db, risk, env
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ reconcile
    def _reconcile(self, s, conds: list[CK.Condition], scopes: set[str], subject: str | None = None) -> dict[str, int]:
        """Upsert one open alert per fingerprint; auto-resolve open alerts in the evaluated scope
        (optionally one subject) whose condition no longer holds. O(k + open)."""
        now = utcnow()
        q = select(MonitoringAlert).where(MonitoringAlert.status != "RESOLVED", MonitoringAlert.scope.in_(scopes))
        if subject is not None:
            q = q.where(MonitoringAlert.subject == subject)
        open_by_fp = {a.fingerprint: a for a in s.scalars(q)}
        raised = refreshed = resolved = 0
        seen = set()
        for c in conds:
            seen.add(c.fingerprint)
            a = open_by_fp.get(c.fingerprint)
            if a is None:
                a = MonitoringAlert(fingerprint=c.fingerprint, scope=c.scope, code=c.code, subject=c.subject, application_id=c.application_id,
                                    severity=c.severity, title=c.title, detail=c.detail, first_seen=now, last_seen=now)
                s.add(a)
                s.flush()
                raised += 1
                if c.severity == "RED":
                    emit(s, "monitoring.alert_raised", c.application_id or c.subject, {"application_id": str(c.application_id) if c.application_id else None,
                                                                                       "code": c.code, "severity": c.severity, "title": c.title})
                    if c.application_id is not None:
                        facts = ", ".join(f"{k.replace('_', ' ')} {', '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in c.detail.items())
                        s.add(CaseNote(application_id=c.application_id, author="monitoring", text=f"Early warning (RED): {c.title} ({facts})."))
            else:
                if SEV_RANK[c.severity] > SEV_RANK[a.severity] and a.status == "ACKNOWLEDGED":
                    a.status = "OPEN"  # it got worse: needs attention again
                a.severity, a.detail, a.last_seen, a.occurrences = c.severity, c.detail, now, a.occurrences + 1
                refreshed += 1
        for fp, a in open_by_fp.items():
            if fp not in seen:
                a.status, a.resolved_by, a.resolved_at = "RESOLVED", "system", now
                resolved += 1
        return {"conditions": len(conds), "raised": raised, "refreshed": refreshed, "resolved": resolved}

    # ------------------------------------------------------------------ cycle
    def run_cycle(self, trigger: str = "schedule", today_month: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        artifact = self.risk.model()
        with self.db.session() as s:
            m_report, m_conds = CK.model(s, artifact)
            o_report, o_conds = CK.ops(s)
            loans, l_conds = CK.portfolio(s, today_month)
            counts = self._reconcile(s, m_conds + o_conds + l_conds, {"MODEL", "OPS", "LOAN"})
            summary = {"score_psi": m_report["score_psi"], "score_band": m_report["score_band"], "sample": m_report["sample"],
                       "ops_status": o_report["status"], "loans": {k: sum(1 for x in loans if x["ews"] == k) for k in ("GREEN", "AMBER", "RED")}}
            run = MonitoringRun(trigger=trigger, duration_ms=int((time.perf_counter() - t0) * 1000), counts=counts, summary=summary)
            s.add(run)
            s.flush()
            return {"run_id": str(run.id), "duration_ms": run.duration_ms, "counts": counts, "summary": summary}

    def recheck_loan(self, app_id: uuid.UUID, today_month: str | None = None) -> dict[str, Any] | None:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or app.status not in MP.MONITORED_STATUSES:
                return None
            report, conds = CK.loan(s, app, today_month)
            self._reconcile(s, conds, {"LOAN"}, subject=app.case_no)
            return report

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _staff(p: Principal) -> None:
        if not p.is_staff:
            raise Forbidden("Monitoring is available to staff only.")

    def model(self, p: Principal, window_days: int) -> dict[str, Any]:
        self._staff(p)
        if not 7 <= window_days <= 365:
            raise Unprocessable("window_days must be 7–365.")
        artifact = self.risk.model()
        with self.db.session() as s:
            report, conds = CK.model(s, artifact, window_days)
        return {**report, "alerts": [c.__dict__ | {"fingerprint": c.fingerprint} for c in conds]}

    def ops(self, p: Principal) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            report, _ = CK.ops(s)
        return report

    def portfolio(self, p: Principal) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            loans, _ = CK.portfolio(s)
        order = {"RED": 0, "AMBER": 1, "GREEN": 2}
        loans.sort(key=lambda x: order[x["ews"]])
        return {"loans": loans, "counts": {k: sum(1 for x in loans if x["ews"] == k) for k in order}}

    def loan(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            report, _ = CK.loan(s, app)
            alerts = s.scalars(select(MonitoringAlert).where(MonitoringAlert.application_id == app_id).order_by(MonitoringAlert.first_seen.desc()).limit(50)).all()
            return {**report, "monitored": app.status in MP.MONITORED_STATUSES, "alerts": [self._alert(a) for a in alerts]}

    @staticmethod
    def _alert(a: MonitoringAlert) -> dict[str, Any]:
        return {"id": str(a.id), "scope": a.scope, "code": a.code, "subject": a.subject, "application_id": str(a.application_id) if a.application_id else None,
                "severity": a.severity, "title": a.title, "detail": a.detail, "status": a.status, "occurrences": a.occurrences,
                "first_seen": a.first_seen.isoformat(), "last_seen": a.last_seen.isoformat(), "acknowledged_by": a.acknowledged_by,
                "note": a.note, "resolved_by": a.resolved_by, "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None}

    def alerts(self, p: Principal, status: str | None, scope: str | None, limit: int = 200) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            q = select(MonitoringAlert)
            if status == "ACTIVE":
                q = q.where(MonitoringAlert.status != "RESOLVED")
            elif status:
                q = q.where(MonitoringAlert.status == status)
            if scope:
                q = q.where(MonitoringAlert.scope == scope)
            rows = s.scalars(q.order_by(MonitoringAlert.status != "OPEN", MonitoringAlert.severity != "RED", MonitoringAlert.last_seen.desc()).limit(limit)).all()
            counts = dict(s.execute(select(MonitoringAlert.severity, func.count()).where(MonitoringAlert.status != "RESOLVED").group_by(MonitoringAlert.severity)).all())
            return {"alerts": [self._alert(a) for a in rows], "active": counts}

    def act(self, p: Principal, alert_id: uuid.UUID, action: str, note: str | None) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            a = s.get(MonitoringAlert, alert_id)
            if a is None:
                raise NotFound("Alert not found.")
            if a.status == "RESOLVED":
                raise Conflict("This alert is already resolved.")
            now = utcnow()
            if action == "ack":
                a.status, a.acknowledged_by, a.acknowledged_at, a.note = "ACKNOWLEDGED", p.user_id, now, (note or "").strip()[:500] or None
            else:
                if len((note or "").strip()) < 5:
                    raise Unprocessable("Say how it was resolved.")
                a.status, a.resolved_by, a.resolved_at, a.note = "RESOLVED", p.user_id, now, note.strip()[:500]
            return self._alert(a)

    def summary(self, p: Principal) -> dict[str, Any]:
        self._staff(p)
        with self.db.session() as s:
            last = s.scalar(select(MonitoringRun).order_by(MonitoringRun.started_at.desc()).limit(1))
            active = dict(s.execute(select(MonitoringAlert.severity, func.count()).where(MonitoringAlert.status != "RESOLVED").group_by(MonitoringAlert.severity)).all())
            return {"last_run": {"at": last.started_at.isoformat(), "trigger": last.trigger, "duration_ms": last.duration_ms, "counts": last.counts,
                                 "summary": last.summary} if last else None, "active_alerts": active, "policy_version": MP.POLICY_VERSION}

    # ------------------------------------------------------------------ dev simulation (demo only)
    def simulate(self, app_id: uuid.UUID, kind: str) -> dict[str, Any]:
        if self.env == "prod":
            raise NotFound("Not available.")
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            primary = next(a for a in app.applicants if a.role == "PRIMARY")
            rep = s.scalar(select(CreditReport).where(CreditReport.applicant_id == primary.id).order_by(CreditReport.pulled_at.desc()).limit(1))
            if rep is None:
                raise Conflict("No credit report to simulate a refresh from.")
            f = dict(rep.features or {})
            if kind == "SCORE_DROP":
                score = (rep.score or 750) - 120
                f["max_dpd_12m"] = max(int(f.get("max_dpd_12m") or 0), 30)
            elif kind == "LOAN_STACKING":
                score = rep.score
                f["enquiries_6m"] = int(f.get("enquiries_6m") or 0) + 4
            else:
                raise Unprocessable("kind must be SCORE_DROP or LOAN_STACKING.")
            s.add(CreditReport(application_id=app.id, applicant_id=primary.id, bureau=rep.bureau, score=score, control_number=f"SIM-{uuid.uuid4().hex[:10]}",
                               features={**f, "score": score}, retain_until=rep.retain_until))
            emit(s, "data.bureau_pulled", app.id, {"application_id": str(app.id), "simulated": True})
        return self.recheck_loan(app_id) or {}

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        n = 0
        for a in dirty:
            try:
                n += self.recheck_loan(uuid.UUID(str(a))) is not None
            except ValueError:  # not an application id: nothing to re-check
                continue
        return n
