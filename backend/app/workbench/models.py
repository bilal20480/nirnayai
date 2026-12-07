"""Feature 11 tables: roster, work items (indexed queue), work events, tasks/queries, notes (docs/11)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class StaffMember(Base):
    __tablename__ = "staff_members"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(16))
    level: Mapped[int] = mapped_column(Integer)
    capacity: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class WorkItem(Base):
    """One row per application in the workbench; the queue is an index range scan on effective_due."""

    __tablename__ = "work_items"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    case_no: Mapped[str] = mapped_column(String(20))
    borrower_name: Mapped[str | None] = mapped_column(String(200))
    product: Mapped[str] = mapped_column(String(16))
    amount_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    app_status: Mapped[str] = mapped_column(String(20))
    stage: Mapped[str] = mapped_column(String(20))
    waiting_on_borrower: Mapped[bool] = mapped_column(Boolean, default=False)
    rules_result: Mapped[str | None] = mapped_column(String(24))
    recommendation: Mapped[str | None] = mapped_column(String(24))
    risk_grade: Mapped[str | None] = mapped_column(String(4))
    fraud_band: Mapped[str | None] = mapped_column(String(8))
    required_level: Mapped[int] = mapped_column(Integer, default=1)
    sla_due_at: Mapped[datetime] = mapped_column(UTCDateTime)
    sla_paused_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sla_paused_seconds: Mapped[int] = mapped_column(Integer, default=0)
    effective_due: Mapped[datetime] = mapped_column(UTCDateTime)
    boosts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    assignee: Mapped[str | None] = mapped_column(String(64))
    assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    open: Mapped[bool] = mapped_column(Boolean, default=True)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sla_met: Mapped[bool | None] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (
        Index("ix_wi_queue", "open", "effective_due", "application_id"),
        Index("ix_wi_assignee", "assignee", "open", "effective_due", "application_id"),
        Index("ix_wi_stage", "stage", "open", "effective_due"),
    )


class WorkEvent(Base):
    __tablename__ = "work_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))  # ASSIGNED | CLAIMED | RELEASED | REASSIGNED | ESCALATED | SLA_PAUSED | SLA_RESUMED | OPENED | CLOSED
    actor: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_we_app", "application_id", "created_at"),)


class WorkTask(Base):
    __tablename__ = "work_tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))      # QUERY (to the borrower) | TASK (internal)
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10))   # OPEN | RESPONDED | DONE | CANCELLED
    assignee: Mapped[str | None] = mapped_column(String(64))
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    response: Mapped[str | None] = mapped_column(Text)
    responded_by: Mapped[str | None] = mapped_column(String(64))
    responded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_by: Mapped[str | None] = mapped_column(String(64))
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    close_note: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (Index("ix_wt_app", "application_id", "created_at"), Index("ix_wt_status", "status", "due_at"))


class CaseNote(Base):
    __tablename__ = "case_notes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    author: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_cn_app", "application_id", "created_at"),)
