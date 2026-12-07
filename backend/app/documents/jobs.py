"""Lease-based work queue on the main database (no broker needed).

Claim = one UPDATE … WHERE id = (oldest queued job by priority) RETURNING …, which SQLite
executes atomically (single writer) and PostgreSQL makes concurrent-safe with
FOR UPDATE SKIP LOCKED in the sub-select. A crashed worker's job becomes claimable again when
its lease expires. Claims use partial indexes on queued / running jobs: O(log n).
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from datetime import timedelta

from sqlalchemy import select, update

from app.core.time import utcnow
from app.documents.enums import DocStatus
from app.documents.models import Document, Job
from app.documents.pipeline import Pipeline, release_blob

log = logging.getLogger("nirnay.worker")


class JobQueue:
    def __init__(self, db, lease_seconds: int, max_attempts: int) -> None:
        self.db = db
        self.lease = timedelta(seconds=lease_seconds)
        self.max_attempts = max_attempts
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"

    def claim(self) -> tuple[uuid.UUID, uuid.UUID | None, int, str, dict | None] | None:
        now = utcnow()
        with self.db.session() as s:
            for cond in ((Job.status == "QUEUED"), (Job.status == "RUNNING") & (Job.leased_until < now)):
                sub = (select(Job.id).where(cond).order_by(Job.priority, Job.created_at).limit(1)
                       .with_for_update(skip_locked=True).scalar_subquery())
                row = s.execute(
                    update(Job).where(Job.id == sub)
                    .values(status="RUNNING", leased_until=now + self.lease, attempts=Job.attempts + 1, worker_id=self.worker_id)
                    .returning(Job.id, Job.document_id, Job.attempts, Job.kind, Job.payload)
                ).first()
                if row:
                    return row[0], row[1], row[2], row[3], row[4]
        return None

    def done(self, job_id: uuid.UUID) -> None:
        with self.db.session() as s:
            s.execute(update(Job).where(Job.id == job_id).values(status="DONE", finished_at=utcnow(), leased_until=None))

    def enqueue(self, s, kind: str, payload: dict, priority: int = 3) -> None:
        s.add(Job(kind=kind, payload=payload, priority=priority))

    def failed(self, job_id: uuid.UUID, document_id: uuid.UUID | None, attempts: int, error: str, blobs) -> None:
        with self.db.session() as s:
            if attempts >= self.max_attempts:
                s.execute(update(Job).where(Job.id == job_id).values(status="FAILED", last_error=error[:2000], finished_at=utcnow()))
                doc = s.get(Document, document_id) if document_id else None
                if doc is not None and doc.status != DocStatus.DELETED.value:
                    doc.status = DocStatus.FAILED.value
                    doc.message = "We could not process this file. Please upload it again or try a different copy."
                    doc.updated_at = utcnow()
                    release_blob(s, blobs, doc.incoming_sha256)
                    doc.incoming_sha256 = None
            else:  # back to the queue; picked up again immediately by the next claim
                s.execute(update(Job).where(Job.id == job_id).values(status="QUEUED", last_error=error[:2000], leased_until=None))
                if document_id:
                    s.execute(update(Document).where(Document.id == document_id, Document.status == DocStatus.PROCESSING.value)
                              .values(status=DocStatus.QUEUED.value))


class Worker:
    def __init__(self, queue: JobQueue, pipeline: Pipeline, blobs) -> None:
        self.queue, self.pipeline, self.blobs = queue, pipeline, blobs
        self.handlers: dict[str, object] = {}  # kind -> callable(payload) for non-document jobs

    def run_once(self) -> bool:
        claimed = self.queue.claim()
        if not claimed:
            return False
        job_id, document_id, attempts, kind, payload = claimed
        try:
            if kind == "process_document":
                status = self.pipeline.process(document_id)
            else:
                status = self.handlers[kind](payload or {})  # type: ignore[operator]
            self.queue.done(job_id)
            log.info("job %s (%s) -> %s", job_id, kind, status)
        except Exception as exc:  # noqa: BLE001 - any failure is retried, then reported
            log.exception("job %s failed (attempt %s)", job_id, attempts)
            self.queue.failed(job_id, document_id, attempts, f"{type(exc).__name__}: {exc}", self.blobs)
        return True

    def drain(self, limit: int = 1000) -> int:
        n = 0
        while n < limit and self.run_once():
            n += 1
        return n

    def run_forever(self, stop: threading.Event, poll_seconds: float) -> None:
        while not stop.is_set():
            if not self.run_once():
                stop.wait(poll_seconds)
