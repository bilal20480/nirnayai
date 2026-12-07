"""Idempotency keys for unsafe POSTs (Stripe-style, see brandur.org/idempotency-keys).

Flow for a request carrying ``Idempotency-Key``:
1. ``claim``: INSERT (user, endpoint, key, request_hash, IN_PROGRESS) in its own short
   transaction. The composite primary key makes the claim atomic.
   * key exists, same hash, DONE        → replay the stored response (no second side effect)
   * key exists, same hash, IN_PROGRESS → 409 (original request still running)
   * key exists, different hash         → 422 (key reused for a different request)
2. Run the operation.
3. ``complete`` stores the response, or ``release`` deletes the claim on failure so the
   client can retry with the same key after fixing the problem.
Rows older than the TTL are purged by ``purge_expired`` (index on created_at).
All lookups are primary-key lookups: O(log n).
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.crypto import sha256_hex
from app.core.db import Database
from app.core.errors import ApiError, Conflict, Unprocessable
from app.core.time import utcnow
from app.intake.models import IdempotencyKey

_KEY = re.compile(r"^[A-Za-z0-9_\-:.]{8,255}$")


class IdempotencyKeyMissing(ApiError):
    status, code, title = 428, "idempotency_key_required", "Idempotency-Key header is required"


def request_fingerprint(method: str, path: str, body: Any) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return sha256_hex(f"{method}\n{path}\n{canonical}".encode())


class IdempotencyStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def claim(self, user_id: str, endpoint: str, key: str | None, request_hash: str) -> tuple[int, dict] | None:
        """Returns a stored (status, body) to replay, or None if this request now owns the key."""
        if not key:
            raise IdempotencyKeyMissing("Send an Idempotency-Key header (any unique string, e.g. a UUID) with this request.")
        if not _KEY.match(key):
            raise Unprocessable("Idempotency-Key must be 8–255 characters: letters, digits, - _ : .")
        try:
            with self._db.session() as s:
                s.add(IdempotencyKey(user_id=user_id, endpoint=endpoint, key=key,
                                     request_hash=request_hash, state="IN_PROGRESS"))
            return None
        except IntegrityError:
            pass
        with self._db.session() as s:
            row = s.get(IdempotencyKey, (user_id, endpoint, key))
            if row is None:  # released between our insert and read; ask client to retry
                raise Conflict("Please retry the request.")
            if row.request_hash != request_hash:
                raise Unprocessable("This Idempotency-Key was already used for a different request.")
            if row.state != "DONE":
                raise Conflict("The same request is still being processed. Please wait a moment.")
            return row.response_status or 200, row.response_body or {}

    def complete(self, user_id: str, endpoint: str, key: str, status: int, body: dict) -> None:
        with self._db.session() as s:
            row = s.get(IdempotencyKey, (user_id, endpoint, key))
            if row is not None:
                row.state, row.response_status, row.response_body = "DONE", status, body

    def release(self, user_id: str, endpoint: str, key: str) -> None:
        with self._db.session() as s:
            s.execute(delete(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id, IdempotencyKey.endpoint == endpoint, IdempotencyKey.key == key))

    def purge_expired(self, ttl_hours: int) -> int:
        cutoff = utcnow() - timedelta(hours=ttl_hours)
        with self._db.session() as s:
            return s.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff)).rowcount or 0

    def exists(self, user_id: str, endpoint: str, key: str) -> bool:  # used by tests
        with self._db.session() as s:
            return s.scalar(select(IdempotencyKey.key).where(
                IdempotencyKey.user_id == user_id, IdempotencyKey.endpoint == endpoint, IdempotencyKey.key == key)) is not None
