"""Feature 13 tables: the offer set per approved application and the acceptance record (docs/13 §5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class OfferSet(Base):
    __tablename__ = "offer_sets"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    decision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("credit_decisions.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10))  # OPEN | ACCEPTED | DECLINED | EXPIRED
    counter_offer: Mapped[bool] = mapped_column(Boolean)
    requested_paise: Mapped[int] = mapped_column(BigInteger)
    sanctioned_paise: Mapped[int] = mapped_column(BigInteger)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    paths: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    review_requests: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    policy_version: Mapped[str] = mapped_column(String(32))
    valid_until: Mapped[datetime] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class OfferAcceptance(Base):
    __tablename__ = "offer_acceptances"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), unique=True)
    option_id: Mapped[str] = mapped_column(String(64))
    terms: Mapped[dict[str, Any]] = mapped_column(JSON)
    terms_sha256: Mapped[str] = mapped_column(String(64))
    declaration_version: Mapped[str] = mapped_column(String(32))
    accepted_by: Mapped[str] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    accepted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
