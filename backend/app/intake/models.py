"""Intake tables.

Design notes (see docs/01 §5–6):
* Primary keys are UUIDv7 (time-ordered) → appends at the right edge of the B-tree.
* Queryable / indexed facts are real columns; the variable form sections of an applicant
  (personal, employment, financials) are JSON validated by Pydantic on every write.
  One case = 1 application row + ≤ 4 applicant rows, so reading a full case is two
  indexed queries regardless of how many fields the form has.
* PAN and mobile are AES-GCM encrypted, with an HMAC "blind index" for exact search.
  Aadhaar is never stored here — only a vault reference and the last 4 digits.
* Money is integer paise.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime


def new_id() -> uuid.UUID:
    return uuid.uuid7()


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    case_no: Mapped[str] = mapped_column(String(20), unique=True)
    owner_id: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(16))
    product: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(32))
    amount_paise: Mapped[int | None] = mapped_column(BigInteger)
    tenure_months: Mapped[int | None] = mapped_column(Integer)
    emi_day: Mapped[int | None] = mapped_column(Integer)
    property: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    primary_name: Mapped[str | None] = mapped_column(String(200))
    dedupe_key: Mapped[str | None] = mapped_column(String(64))
    precheck: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    checklist: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    policy_version: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    applicants: Mapped[list[Applicant]] = relationship(
        back_populates="application", order_by="Applicant.position", cascade="all, delete-orphan", lazy="selectin",
    )

    # Optimistic locking: every UPDATE is "... WHERE id=? AND version=?" and bumps version.
    __mapper_args__ = {"version_id_col": version}

    __table_args__ = (
        # staff queue by status, newest first (keyset)
        Index("ix_app_status_created", "status", "created_at", "id"),
        # borrower's own cases (keyset)
        Index("ix_app_owner_created", "owner_id", "created_at", "id"),
        # staff "all statuses" view (keyset)
        Index("ix_app_created", "created_at", "id"),
        # draft-expiry sweep
        Index("ix_app_status_updated", "status", "updated_at"),
        # one active application per borrower PAN + product + property (partial unique index:
        # only open cases are in it, so closed cases never block a new application)
        Index(
            "uq_app_dedupe_active", "dedupe_key", unique=True,
            sqlite_where=text("dedupe_key IS NOT NULL AND closed_at IS NULL"),
            postgresql_where=text("dedupe_key IS NOT NULL AND closed_at IS NULL"),
        ),
    )


class Applicant(Base):
    __tablename__ = "applicants"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(Integer)  # 0 = primary, 1..3 co-applicants
    relationship_to_primary: Mapped[str | None] = mapped_column(String(32))
    full_name: Mapped[str | None] = mapped_column(String(200))
    personal: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    employment: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    financials: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    pan_enc: Mapped[str | None] = mapped_column(Text)
    pan_hmac: Mapped[str | None] = mapped_column(String(64))
    mobile_enc: Mapped[str | None] = mapped_column(Text)
    aadhaar_ref: Mapped[str | None] = mapped_column(String(40))
    aadhaar_last4: Mapped[str | None] = mapped_column(String(4))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    application: Mapped[Application] = relationship(back_populates="applicants")

    __table_args__ = (
        UniqueConstraint("application_id", "position", name="uq_applicant_position"),
        Index("ix_applicant_pan_hmac", "pan_hmac"),
    )


class Consent(Base):
    """Append-only. The latest row per (applicant, purpose) is the current state."""

    __tablename__ = "consents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(String(32))
    granted: Mapped[bool] = mapped_column(Boolean)
    notice_version: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[str] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_consent_latest", "applicant_id", "purpose", "created_at"),)


class StatusHistory(Base):
    """Append-only audit of every status change (input to the Decision Passport, F12)."""

    __tablename__ = "application_status_history"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_role: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_history_app_created", "application_id", "created_at"),)


class StatusCount(Base):
    """Running totals per status, updated in the same transaction as each change.
    Dashboards read S rows instead of COUNT(*) over all applications."""

    __tablename__ = "status_counts"

    status: Mapped[str] = mapped_column(String(20), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, default=0)


class CaseCounter(Base):
    """Per-year sequence for human case numbers (NIR-2026-000123)."""

    __tablename__ = "case_counters"

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    last: Mapped[int] = mapped_column(BigInteger, default=0)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))  # IN_PROGRESS | DONE
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_idem_created", "created_at"),)


class OutboxEvent(Base):
    __tablename__ = "outbox"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    topic: Mapped[str] = mapped_column(String(64))
    aggregate_id: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING | PUBLISHED | DEAD
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (
        Index(
            "ix_outbox_pending", "next_attempt_at", "id",
            sqlite_where=text("status = 'PENDING'"), postgresql_where=text("status = 'PENDING'"),
        ),
        Index("ix_outbox_aggregate", "aggregate_id", "created_at"),
    )
