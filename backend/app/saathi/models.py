"""Feature 17 tables: borrower notifications (exactly once per event) and the Saathi conversation log."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class Notification(Base):
    __tablename__ = "saathi_notifications"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(String(64), unique=True)   # outbox event: redelivery cannot duplicate
    user_id: Mapped[str] = mapped_column(String(64))
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(600))
    link: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_notif_user", "user_id", "read_at", "created_at"),)


class SaathiMessage(Base):
    """Audit trail of what Saathi told whom, and from which facts (kept 90 days)."""

    __tablename__ = "saathi_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16))
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    question: Mapped[str] = mapped_column(Text)
    intent: Mapped[str] = mapped_column(String(24))
    lang: Mapped[str] = mapped_column(String(4))
    answer: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(12))   # ENGINE | LLM | FALLBACK
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_saathi_msg_user", "user_id", "created_at"), Index("ix_saathi_msg_created", "created_at"))
