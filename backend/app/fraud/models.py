"""Feature 8 tables: identifier index, assessments, FCU reviews (docs/08 §3, §5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class FraudKey(Base):
    """One identifier held by one applicant (or the application, for PROPERTY). The bipartite
    application–identifier graph is implicit in the (key, kind) index."""

    __tablename__ = "fraud_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(12))
    key: Mapped[str] = mapped_column(String(64))       # blind index (HMAC), never the raw value
    person: Mapped[str] = mapped_column(String(64))    # who holds it: PAN index, else name+DOB index
    identity: Mapped[str | None] = mapped_column(String(64))  # name+DOB index (PAN mismatch check)
    display: Mapped[str] = mapped_column(String(80))   # masked, for the FCU
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_fk_key", "key", "kind"), Index("ix_fk_app", "application_id"))


class FraudAssessment(Base):
    __tablename__ = "fraud_assessments"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    inputs_hash: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(40))
    trigger: Mapped[str] = mapped_column(String(48))
    score: Mapped[int] = mapped_column(Integer)
    band: Mapped[str] = mapped_column(String(8))
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    graph: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_fa_app", "application_id", "created_at"), Index("ix_fa_band", "band", "created_at"))


class FraudReview(Base):
    __tablename__ = "fraud_reviews"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    assessment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fraud_assessments.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(12))  # CLEARED | CONFIRMED
    note: Mapped[str] = mapped_column(String(1000))
    reviewer: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_fr_app", "application_id", "created_at"), Index("ix_fr_decision", "decision"))
