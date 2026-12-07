"""Transactional outbox: reliable events without Kafka.

``emit`` adds an event row inside the caller's transaction, so the state change and the
event commit together or not at all. ``Relay.run_once`` claims a batch of due events
(``FOR UPDATE SKIP LOCKED`` on PostgreSQL so several relays never block each other; SQLite
serialises writers anyway), calls subscribers, and marks them published.

Delivery is at-least-once: subscribers must be idempotent (dedupe on ``event["id"]``).
Failures retry with exponential backoff (2^attempts s, max 1 h); after ``MAX_ATTEMPTS``
the event is marked DEAD for manual review.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import Database
from app.core.time import utcnow
from app.intake.models import OutboxEvent

log = logging.getLogger("nirnay.outbox")

MAX_ATTEMPTS = 10
Handler = Callable[[dict[str, Any]], None]


def emit(session: Session, topic: str, aggregate_id: uuid.UUID | str, payload: dict[str, Any]) -> OutboxEvent:
    event = OutboxEvent(topic=topic, aggregate_id=str(aggregate_id), payload=payload)
    session.add(event)
    return event


class Relay:
    def __init__(self, db: Database, batch_size: int = 100) -> None:
        self._db = db
        self._batch = batch_size
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._after_batch: list[Callable[[], object]] = []

    def subscribe(self, topic: str, handler: Handler) -> None:
        """Register a handler; ``"*"`` receives every topic."""
        self._handlers[topic].append(handler)

    def after_batch(self, fn: Callable[[], object]) -> None:
        """Called once after each delivered batch (used to coalesce work triggered by many events)."""
        self._after_batch.append(fn)

    def run_once(self) -> int:
        n = self._run_batch()
        if n:
            for fn in self._after_batch:
                fn()
        return n

    def _run_batch(self) -> int:
        """Deliver one batch. Returns the number of events processed. O(log n + batch)."""
        now = utcnow()
        with self._db.session() as s:
            rows = s.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.status == "PENDING", OutboxEvent.next_attempt_at <= now)
                .order_by(OutboxEvent.next_attempt_at, OutboxEvent.id)
                .limit(self._batch)
                .with_for_update(skip_locked=True)
            ).all()
            for ev in rows:
                message = {
                    "id": str(ev.id), "topic": ev.topic, "aggregate_id": ev.aggregate_id,
                    "payload": ev.payload, "created_at": ev.created_at.isoformat(),
                }
                try:
                    for h in (*self._handlers.get(ev.topic, ()), *self._handlers.get("*", ())):
                        h(message)
                except Exception as exc:  # one bad event must not block the batch
                    ev.attempts += 1
                    ev.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                    if ev.attempts >= MAX_ATTEMPTS:
                        ev.status = "DEAD"
                        log.error("outbox event %s is DEAD after %s attempts", ev.id, ev.attempts)
                    else:
                        ev.next_attempt_at = now + timedelta(seconds=min(2 ** ev.attempts, 3600))
                    continue
                ev.status = "PUBLISHED"
                ev.published_at = now
                ev.attempts += 1
            return len(rows)
