"""KYC tables (Feature 3). See docs/03 §3.7."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Date, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class KycProfile(Base):
    __tablename__ = "kyc_profiles"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="NOT_STARTED")
    method: Mapped[str | None] = mapped_column(String(24))  # AADHAAR_EKYC | DIGILOCKER | CKYC | DOCUMENT
    mobile_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    pan_status: Mapped[str | None] = mapped_column(String(16))
    face_score: Mapped[float | None] = mapped_column(Float)
    liveness_passed: Mapped[bool | None] = mapped_column(Boolean)
    screening: Mapped[str | None] = mapped_column(String(16))  # CLEAR | POTENTIAL | CONFIRMED | FALSE_POSITIVE
    identity_confidence: Mapped[float | None] = mapped_column(Float)
    risk_category: Mapped[str | None] = mapped_column(String(8))
    rekyc_due_on: Mapped[date | None] = mapped_column(Date)
    reasons: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    sources: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # identity facts per source (no full IDs)
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    review_note: Mapped[str | None] = mapped_column(String(500))
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (Index("ix_kyc_status", "status", "updated_at"), Index("ix_kyc_app", "application_id"))


class KycCheck(Base):
    """Append-only log of every verification attempt (audit trail for the Decision Passport)."""

    __tablename__ = "kyc_checks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    check_type: Mapped[str] = mapped_column(String(24))
    provider: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(16))  # PASS | FAIL | REVIEW | ERROR | PENDING
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # never contains full identifiers
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    actor_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_kyccheck_applicant", "applicant_id", "check_type", "created_at"),)


class OtpChallenge(Base):
    __tablename__ = "otp_challenges"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    purpose: Mapped[str] = mapped_column(String(24))
    subject_hmac: Mapped[str] = mapped_column(String(64))
    code_hmac: Mapped[str] = mapped_column(String(64))
    salt: Mapped[str] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_otp_subject", "purpose", "subject_hmac", "created_at"),)


class RateCounter(Base):
    """Fixed-window counters: one row per (key, window). O(1) check-and-increment."""

    __tablename__ = "rate_counters"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(UTCDateTime, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class ProviderCache(Base):
    __tablename__ = "provider_cache"

    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_cache_expiry", "expires_at"),)


class LivenessSession(Base):
    __tablename__ = "liveness_sessions"

    nonce: Mapped[str] = mapped_column(String(48), primary_key=True)
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    sequence: Mapped[list[str]] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class WatchlistEntry(Base):
    __tablename__ = "watchlist_entries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    list_name: Mapped[str] = mapped_column(String(16))  # UNSC | MHA | SAMPLE
    external_ref: Mapped[str] = mapped_column(String(64))
    entry_type: Mapped[str] = mapped_column(String(12))  # INDIVIDUAL | ENTITY
    names: Mapped[list[str]] = mapped_column(JSON)  # primary first, then aliases
    birth_dates: Mapped[list[str]] = mapped_column(JSON, default=list)  # ISO dates or YYYY
    nationality: Mapped[str | None] = mapped_column(String(80))
    list_version: Mapped[str] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("list_name", "external_ref", name="uq_watch_ref"), Index("ix_watch_active", "active"))


class ScreeningResult(Base):
    __tablename__ = "screening_results"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    list_version: Mapped[str] = mapped_column(String(200))
    best_score: Mapped[float] = mapped_column(Float)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    decision: Mapped[str] = mapped_column(String(16))
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    review_note: Mapped[str | None] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(String(16), default="ONBOARDING")  # ONBOARDING | LIST_UPDATE
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_screen_applicant", "applicant_id", "created_at"), Index("ix_screen_decision", "decision"))
