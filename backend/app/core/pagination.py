"""Opaque keyset cursors.

A cursor encodes the sort key of the last row on the page: (timestamp, id). The next page
is ``WHERE (created_at, id) < (cursor.ts, cursor.id)`` on a composite index, so every page
costs O(log n + k) no matter how deep, and new rows never shift existing pages.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime

from app.core.errors import Unprocessable


def encode_cursor(ts: datetime, row_id: uuid.UUID) -> str:
    raw = json.dumps({"t": ts.isoformat(), "i": str(row_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        return datetime.fromisoformat(data["t"]), uuid.UUID(data["i"])
    except Exception as exc:
        raise Unprocessable("Invalid cursor.", errors=[{"field": "cursor", "message": "Invalid cursor"}]) from exc
