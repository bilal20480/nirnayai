"""Tables for Feature 6 (docs/06 §3.6)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Date, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class MarketTransaction(Base):
    """A registered sale (synthetic in this build; a registration-data feed in production)."""
    __tablename__ = "market_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    city: Mapped[str] = mapped_column(String(40))
    locality: Mapped[str] = mapped_column(String(60))
    pincode: Mapped[str] = mapped_column(String(6))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    geohash: Mapped[str] = mapped_column(String(9))
    segment: Mapped[str] = mapped_column(String(12))
    area_sqft: Mapped[int] = mapped_column(Integer)
    floor: Mapped[int | None] = mapped_column(Integer)
    age_years: Mapped[int] = mapped_column(Integer)
    price_paise: Mapped[int] = mapped_column(BigInteger)
    sale_date: Mapped[date] = mapped_column(Date)
    project: Mapped[str | None] = mapped_column(String(120))

    __table_args__ = (Index("ix_mkt_seg_geo", "segment", "geohash", "sale_date"),)


class PriceIndex(Base):
    __tablename__ = "price_index"

    city: Mapped[str] = mapped_column(String(40), primary_key=True)
    month: Mapped[str] = mapped_column(String(7), primary_key=True)  # YYYY-MM
    value: Mapped[float] = mapped_column(Float)


class CircleRate(Base):
    __tablename__ = "circle_rates"

    pincode: Mapped[str] = mapped_column(String(6), primary_key=True)
    segment: Mapped[str] = mapped_column(String(12), primary_key=True)
    city: Mapped[str] = mapped_column(String(40))
    locality: Mapped[str] = mapped_column(String(60))
    rate_per_sqft_paise: Mapped[int] = mapped_column(BigInteger)
    effective_from: Mapped[date] = mapped_column(Date)


class Locality(Base):
    """PIN-code centroid, used when a property has no project location."""
    __tablename__ = "localities"

    pincode: Mapped[str] = mapped_column(String(6), primary_key=True)
    city: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(60))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)


class Project(Base):
    """RERA registry simulation."""
    __tablename__ = "projects"

    rera_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(120), index=True)
    promoter: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(40))
    pincode: Mapped[str] = mapped_column(String(6))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))  # REGISTERED | LAPSED | REVOKED | COMPLETED
    valid_until: Mapped[date] = mapped_column(Date)
    approved_for_funding: Mapped[bool] = mapped_column(Boolean, default=False)
    progress_pct: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    floors: Mapped[int] = mapped_column(Integer)


class Valuer(Base):
    __tablename__ = "valuers"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # also the valuer login id
    name: Mapped[str] = mapped_column(String(120))
    firm: Mapped[str] = mapped_column(String(120))
    independent: Mapped[bool] = mapped_column(Boolean)  # False = lender in-house technical officer
    cities: Mapped[list[str]] = mapped_column(JSON)
    linked_parties: Mapped[list[str]] = mapped_column(JSON, default=list)  # builders / people the valuer is related to
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class PropertyValuation(Base):
    __tablename__ = "property_valuations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(10))  # AVM | VALUER
    valuer_id: Mapped[str | None] = mapped_column(ForeignKey("valuers.id"))
    status: Mapped[str] = mapped_column(String(12))  # DONE | ASSIGNED | SUBMITTED | CANCELLED
    round: Mapped[int] = mapped_column(Integer, default=1)  # 2 = third (tie-break) report
    value_paise: Mapped[int | None] = mapped_column(BigInteger)
    rate_per_sqft_paise: Mapped[int | None] = mapped_column(BigInteger)
    low_paise: Mapped[int | None] = mapped_column(BigInteger)
    high_paise: Mapped[int | None] = mapped_column(BigInteger)
    confidence: Mapped[str | None] = mapped_column(String(8))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    inputs_hash: Mapped[str | None] = mapped_column(String(64))
    project_key: Mapped[str | None] = mapped_column(String(120))
    policy_version: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_pv_app", "application_id", "kind", "created_at"), Index("ix_pv_valuer", "valuer_id", "status"),
                      Index("ix_pv_project", "project_key", "created_at"))


class PropertyCheck(Base):
    __tablename__ = "property_checks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    check: Mapped[str] = mapped_column(String(16))
    result: Mapped[str] = mapped_column(String(8))  # PASS | FLAG | FAIL | PENDING
    message: Mapped[str] = mapped_column(String(300))
    staff_only: Mapped[bool] = mapped_column(Boolean, default=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("application_id", "check", name="uq_prop_check"),)


class Collateral(Base):
    """The value Feature 5 uses for LTV, with its basis."""
    __tablename__ = "collateral"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))  # PROVISIONAL (AVM only) | FINAL (valuer reports in) | REVIEW
    market_value_paise: Mapped[int] = mapped_column(BigInteger)
    ltv_value_paise: Mapped[int] = mapped_column(BigInteger)
    realisable_paise: Mapped[int] = mapped_column(BigInteger)
    distress_paise: Mapped[int] = mapped_column(BigInteger)
    basis: Mapped[str] = mapped_column(String(300))
    construction_stage_pct: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AvmCalibration(Base):
    __tablename__ = "avm_calibration"

    city: Mapped[str] = mapped_column(String(40), primary_key=True)
    segment: Mapped[str] = mapped_column(String(12), primary_key=True)
    q80: Mapped[float] = mapped_column(Float)
    q90: Mapped[float] = mapped_column(Float)
    n: Mapped[int] = mapped_column(Integer)
    built_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
