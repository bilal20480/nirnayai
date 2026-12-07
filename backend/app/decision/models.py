"""Feature 10 tables: the credit decision and committee sign-offs (docs/10 §6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class CreditDecision(Base):
    """One final decision per application; the evidence block lets Feature 12 replay it."""

    __tablename__ = "credit_decisions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), unique=True)
    outcome: Mapped[str] = mapped_column(String(10))          # APPROVED | DECLINED
    channel: Mapped[str] = mapped_column(String(8))           # MANUAL | STP
    recommendation: Mapped[str] = mapped_column(String(24))   # what the system recommended at the time
    requested_paise: Mapped[int] = mapped_column(BigInteger)
    amount_paise: Mapped[int | None] = mapped_column(BigInteger)
    tenure_months: Mapped[int | None] = mapped_column(Integer)
    rate_pa: Mapped[str | None] = mapped_column(String(8))
    emi_paise: Mapped[int | None] = mapped_column(BigInteger)
    counter_offer: Mapped[bool] = mapped_column(Boolean, default=False)
    conditions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)          # staff view
    borrower_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    bureau_notice: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    authority_level: Mapped[int] = mapped_column(Integer)
    authority: Mapped[str] = mapped_column(String(20))
    decided_by: Mapped[list[dict[str, Any]]] = mapped_column(JSON)                     # [{by, role, at, note}]
    referral_notes: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
    policy_version: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_decision_outcome", "outcome", "created_at"),)


class DecisionSignoff(Base):
    """First signature on a committee case; void if the evaluation it was given on changes."""

    __tablename__ = "decision_signoffs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    evaluation_id: Mapped[uuid.UUID] = mapped_column()
    signed_by: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(String(1000))
    referral_notes: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("application_id", "evaluation_id", "signed_by", name="uq_signoff"),)
