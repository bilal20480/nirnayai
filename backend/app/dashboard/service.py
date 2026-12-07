"""Management dashboard: event-driven, exactly-once daily rollups; KPIs vs the previous period,
funnel, TAT percentiles from histograms, daily series, live book and operations (docs/16)."""

from __future__ import annotations

import bisect
import threading
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Forbidden, Unprocessable
from app.core.time import IST, today_ist, utcnow
from app.dashboard.models import MetricDaily, MetricEvent
from app.intake.models import Application, OutboxEvent, StatusCount
from app.monitoring.models import MonitoringAlert
from app.risk.models import RiskAssessment
from app.workbench.models import WorkItem

TAT_EDGES = (1, 2, 4, 8, 12, 24, 36, 48, 72, 96, 120, 168, 240, 336)  # hours; last bucket is open-ended
TOPICS = ("application.submitted", "decision.approved", "decision.declined", "offer.accepted", "offer.declined", "offer.expired",
          "sanction.signed", "sanction.exited", "fraud.confirmed", "monitoring.alert_raised")
EVENT_RETENTION_DAYS = 30
PERIODS = (7, 30, 90)


def tat_bucket(hours: float) -> int:
    return bisect.bisect_left(TAT_EDGES, hours)


def tat_quantile(buckets: list[int], q: float) -> float | None:
    """Quantile from bucket counts, linear inside the bucket: O(B)."""
    n = sum(buckets)
    if n == 0:
        return None
    target, acc = q * n, 0
    for i, c in enumerate(buckets):
        if c and acc + c >= target:
            lo = 0 if i == 0 else TAT_EDGES[i - 1]
            hi = TAT_EDGES[i] if i < len(TAT_EDGES) else TAT_EDGES[-1] * 2
            return round(lo + (hi - lo) * ((target - acc) / c), 1)
        acc += c
    return float(TAT_EDGES[-1] * 2)


def _day(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(IST).date()


class DashboardService:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._queue: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ rollup (exactly once)
    def _metrics_for(self, s, ev: dict[str, Any]) -> tuple[list[tuple[str, int]], str]:
        topic, p = ev["topic"], ev.get("payload") or {}
        aid = _uuid(p.get("application_id") or ev.get("aggregate_id"))
        app = s.get(Application, aid) if aid else None
        out: list[tuple[str, int]] = []
        if topic == "application.submitted":
            out = [("submitted", 1), ("submitted_amount", int(p.get("amount_paise") or (app.amount_paise if app else 0) or 0))]
        elif topic in ("decision.approved", "decision.declined"):
            out = [("decided", 1)]
            if topic == "decision.approved":
                out += [("approved", 1), ("approved_amount", int(p.get("amount") or 0))]
                if p.get("channel") == "STP":
                    out.append(("stp", 1))
                if p.get("counter_offer"):
                    out.append(("counter_offers", 1))
            else:
                out.append(("declined", 1))
            if app is not None and app.submitted_at is not None:
                hours = (datetime.fromisoformat(ev["created_at"]) - app.submitted_at).total_seconds() / 3600
                out.append((f"tat_b{tat_bucket(max(0.0, hours))}", 1))
        elif topic == "offer.accepted":
            out = [("offers_accepted", 1), ("accepted_amount", int(p.get("amount") or 0))]
        elif topic == "offer.declined":
            out = [("offers_declined", 1)]
        elif topic == "offer.expired":
            out = [("offers_expired", 1)]
        elif topic == "sanction.signed":
            out = [("sanctioned", 1), ("sanctioned_amount", int(app.amount_paise or 0) if app else 0)]
        elif topic == "sanction.exited":
            out = [("cooling_off_exits", 1)]
        elif topic == "fraud.confirmed":
            out = [("fraud_confirmed", 1)]
        elif topic == "monitoring.alert_raised" and p.get("severity") == "RED":
            out = [("red_alerts", 1)]
        return out, (app.product if app else "UNKNOWN")

    def apply(self, ev: dict[str, Any]) -> bool:
        """Apply one outbox event once. Returns False if it was already applied (or irrelevant)."""
        if ev.get("topic") not in TOPICS:
            return False
        try:
            with self.db.session() as s:
                s.add(MetricEvent(event_id=str(ev["id"])))
                s.flush()  # a duplicate event id fails here and nothing below happens
                metrics, product = self._metrics_for(s, ev)
                day = _day(ev["created_at"])
                for metric, v in metrics:
                    for dim in ("ALL", product):
                        row = s.get(MetricDaily, (day, metric, dim))
                        if row is None:
                            s.add(MetricDaily(day=day, metric=metric, dim=dim, value=v))
                            s.flush()
                        else:
                            row.value += v
            return True
        except IntegrityError:
            return False

    def backfill(self) -> int:
        """Replay stored outbox events once (only when the rollup is empty): O(E)."""
        with self.db.session() as s:
            if s.scalar(select(MetricDaily.day).limit(1)) is not None:
                return 0
            rows = s.execute(select(OutboxEvent.id, OutboxEvent.topic, OutboxEvent.aggregate_id, OutboxEvent.payload, OutboxEvent.created_at)
                             .where(OutboxEvent.topic.in_(TOPICS)).order_by(OutboxEvent.created_at)).all()
        n = 0
        for i, t, agg, payload, created in rows:
            n += self.apply({"id": str(i), "topic": t, "aggregate_id": agg, "payload": payload, "created_at": created.isoformat()})
        return n

    def purge(self) -> int:
        cutoff = utcnow() - timedelta(days=EVENT_RETENTION_DAYS)
        with self.db.session() as s:
            return s.query(MetricEvent).filter(MetricEvent.applied_at < cutoff).delete()

    # ------------------------------------------------------------------ read
    def _sums(self, s, start: date, end: date, dim: str = "ALL") -> dict[str, int]:
        return dict(s.execute(select(MetricDaily.metric, func.sum(MetricDaily.value)).where(
            MetricDaily.day >= start, MetricDaily.day <= end, MetricDaily.dim == dim).group_by(MetricDaily.metric)).all())

    @staticmethod
    def _kpis(m: dict[str, int]) -> dict[str, Any]:
        g = lambda k: int(m.get(k, 0))  # noqa: E731
        decided, offers = g("decided"), g("offers_accepted") + g("offers_declined") + g("offers_expired")
        buckets = [g(f"tat_b{i}") for i in range(len(TAT_EDGES) + 1)]
        return {
            "submitted": g("submitted"), "submitted_amount": g("submitted_amount"), "decided": decided, "approved": g("approved"),
            "declined": g("declined"), "approval_rate_pct": round(100 * g("approved") / decided, 1) if decided else None,
            "stp_share_pct": round(100 * g("stp") / g("approved"), 1) if g("approved") else None, "counter_offers": g("counter_offers"),
            "approved_amount": g("approved_amount"), "offers_accepted": g("offers_accepted"),
            "offer_acceptance_pct": round(100 * g("offers_accepted") / offers, 1) if offers else None,
            "sanctioned": g("sanctioned"), "sanctioned_amount": g("sanctioned_amount"), "cooling_off_exits": g("cooling_off_exits"),
            "fraud_confirmed": g("fraud_confirmed"), "red_alerts": g("red_alerts"),
            "tat_p50_hours": tat_quantile(buckets, 0.5), "tat_p90_hours": tat_quantile(buckets, 0.9), "tat_buckets": buckets,
        }

    def overview(self, p: Principal, days: int) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("The dashboard is available to staff only.")
        if days not in PERIODS:
            raise Unprocessable(f"days must be one of {PERIODS}.")
        end = today_ist()
        start = end - timedelta(days=days - 1)
        prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=days)
        with self.db.session() as s:
            cur, prev = self._kpis(self._sums(s, start, end)), self._kpis(self._sums(s, prev_start, prev_end))
            deltas = {k: (round(cur[k] - prev[k], 1) if isinstance(cur[k], (int, float)) and isinstance(prev[k], (int, float)) else None)
                      for k in cur if k != "tat_buckets"}
            series_rows = s.execute(select(MetricDaily.day, MetricDaily.metric, MetricDaily.value).where(
                MetricDaily.day >= start, MetricDaily.day <= end, MetricDaily.dim == "ALL",
                MetricDaily.metric.in_(("submitted", "approved", "declined", "sanctioned")))).all()
            by_day: dict[date, dict[str, int]] = defaultdict(dict)
            for d, m, v in series_rows:
                by_day[d][m] = v
            series = [{"day": (start + timedelta(days=i)).isoformat(), **{m: by_day.get(start + timedelta(days=i), {}).get(m, 0)
                                                                       for m in ("submitted", "approved", "declined", "sanctioned")}} for i in range(days)]
            products = defaultdict(dict)
            for dim, m, v in s.execute(select(MetricDaily.dim, MetricDaily.metric, func.sum(MetricDaily.value)).where(
                    MetricDaily.day >= start, MetricDaily.day <= end, MetricDaily.dim != "ALL",
                    MetricDaily.metric.in_(("submitted", "approved", "approved_amount", "sanctioned"))).group_by(MetricDaily.dim, MetricDaily.metric)):
                products[dim][m] = int(v)
            funnel_keys = (("submitted", "Submitted"), ("decided", "Decided"), ("approved", "Approved"), ("offers_accepted", "Offer accepted"), ("sanctioned", "Sanctioned"))
            funnel, prev_n = [], None
            for k, label in funnel_keys:
                n = cur[k]
                funnel.append({"stage": k, "label": label, "count": n, "step_pct": round(100 * n / prev_n, 1) if prev_n else None})
                prev_n = n or None
            live = self._live(s)
        return {"period": {"days": days, "from": start.isoformat(), "to": end.isoformat(), "previous_from": prev_start.isoformat(),
                           "previous_to": prev_end.isoformat()},
                "kpis": cur, "previous": prev, "deltas": deltas, "funnel": funnel, "series": series,
                "products": [{"product": k, **v} for k, v in sorted(products.items())], "live": live,
                "tat_edges": list(TAT_EDGES), "note": "Funnel stages are counts of events in the period (flow), not one cohort followed through."}

    def _live(self, s) -> dict[str, Any]:
        now = utcnow()
        status = {r.status: r.count for r in s.scalars(select(StatusCount))}
        wb = {"open": s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True))) or 0,
              "overdue": s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True), WorkItem.sla_due_at < now,
                                                                                    WorkItem.sla_paused_at.is_(None))) or 0,
              "ready": s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(True), WorkItem.stage.in_(("READY_TO_DECIDE", "AWAITING_SIGNATURE")))) or 0}
        closed = s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(False), WorkItem.sla_met.is_not(None))) or 0
        met = s.scalar(select(func.count()).select_from(WorkItem).where(WorkItem.open.is_(False), WorkItem.sla_met.is_(True))) or 0
        wb["sla_met_pct"] = round(100 * met / closed, 1) if closed else None
        alerts = dict(s.execute(select(MonitoringAlert.severity, func.count()).where(MonitoringAlert.status != "RESOLVED").group_by(MonitoringAlert.severity)).all())
        # the book: approved + sanctioned exposure, grade mix and expected loss from each loan's latest risk snapshot
        apps = s.execute(select(Application.id, Application.status, Application.amount_paise).where(Application.status.in_(("APPROVED", "SANCTIONED")))).all()
        latest = select(RiskAssessment.application_id, func.max(RiskAssessment.created_at).label("at")).where(
            RiskAssessment.application_id.in_([a[0] for a in apps])).group_by(RiskAssessment.application_id).subquery()
        risks = {r.application_id: r for r in s.scalars(select(RiskAssessment).join(latest, (latest.c.application_id == RiskAssessment.application_id)
                                                                                    & (latest.c.at == RiskAssessment.created_at)))} if apps else {}
        grades: dict[str, int] = defaultdict(int)
        exposure = el = 0
        for aid, st, amount in apps:
            exposure += amount or 0
            r = risks.get(aid)
            if r is not None:
                grades[r.grade] += amount or 0
                el += int(r.result.get("el") or 0)
        return {"status_counts": status, "workbench": wb, "alerts": alerts,
                "book": {"loans": len(apps), "sanctioned": sum(1 for a in apps if a[1] == "SANCTIONED"), "exposure": exposure, "expected_loss": el,
                         "el_bps": round(10_000 * el / exposure, 1) if exposure else None, "grade_exposure": dict(sorted(grades.items()))}}

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        with self._lock:  # applied after the relay batch commits (same pattern as the other subscribers)
            self._queue.append(event)

    def flush(self) -> int:
        with self._lock:
            q, self._queue = self._queue, []
        return sum(1 for ev in q if self.apply(ev))


def _uuid(x):
    try:
        return uuid.UUID(str(x))
    except (ValueError, TypeError):
        return None
