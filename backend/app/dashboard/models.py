"""Feature 16 tables: daily metric rollup and the processed-event set (docs/16 §2)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime


class MetricDaily(Base):
    __tablename__ = "metric_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metric: Mapped[str] = mapped_column(String(32), primary_key=True)
    dim: Mapped[str] = mapped_column(String(24), primary_key=True)  # "ALL" or a product
    value: Mapped[int] = mapped_column(BigInteger, default=0)


class MetricEvent(Base):
    """Outbox event ids already applied: makes the at-least-once bus exactly-once for counters."""

    __tablename__ = "metric_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
