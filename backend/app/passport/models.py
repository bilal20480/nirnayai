"""Feature 12 table: signed, hash-chained decision passports (docs/12 §5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class DecisionPassport(Base):
    __tablename__ = "decision_passports"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), unique=True)
    decision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("credit_decisions.id", ondelete="CASCADE"), unique=True)
    seq: Mapped[int] = mapped_column(Integer, unique=True)          # ledger position
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    leaf_hashes: Mapped[list[str]] = mapped_column(JSON)
    root: Mapped[str] = mapped_column(String(64))
    prev_chain_hash: Mapped[str] = mapped_column(String(64))
    chain_hash: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str] = mapped_column(String(100))
    key_id: Mapped[str] = mapped_column(String(16))
    signed_at: Mapped[str] = mapped_column(String(40))              # exact text that was signed
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
