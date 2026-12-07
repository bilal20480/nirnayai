"""Feature 4 tables: consents, unified bank ledger, bureau, GST, tax (docs/04 §3.7)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class DataConsent(Base):
    __tablename__ = "data_consents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(12))  # AA | BUREAU | GST | ITR
    handle: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(12))  # PENDING | ACTIVE | FETCHED | REJECTED | REVOKED | EXPIRED | FAILED
    purpose: Mapped[str] = mapped_column(String(64))
    artefact: Mapped[dict[str, Any]] = mapped_column(JSON)
    data_from: Mapped[date | None] = mapped_column(Date)
    data_to: Mapped[date | None] = mapped_column(Date)
    data_life_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    message: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_dc_applicant", "applicant_id", "source", "created_at"),)


class AaNotification(Base):
    __tablename__ = "aa_notifications"

    notification_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    handle: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(24))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class FinAccount(Base):
    __tablename__ = "fin_accounts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    account_hmac: Mapped[str] = mapped_column(String(64))
    masked_number: Mapped[str] = mapped_column(String(24))
    bank: Mapped[str | None] = mapped_column(String(80))
    ifsc: Mapped[str | None] = mapped_column(String(11))
    account_type: Mapped[str | None] = mapped_column(String(16))
    holder_name: Mapped[str | None] = mapped_column(String(120))
    sources: Mapped[list[str]] = mapped_column(JSON, default=list)  # AA, DOCUMENT
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    retain_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("applicant_id", "account_hmac", name="uq_finacct"),)


class FinTransaction(Base):
    __tablename__ = "fin_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fin_accounts.id", ondelete="CASCADE"))
    txn_key: Mapped[str] = mapped_column(String(64))
    txn_date: Mapped[date] = mapped_column(Date)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    direction: Mapped[str] = mapped_column(String(6))  # CREDIT | DEBIT
    balance_paise: Mapped[int | None] = mapped_column(BigInteger)
    mode: Mapped[str | None] = mapped_column(String(16))
    narration: Mapped[str] = mapped_column(String(300))
    reference: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(10))

    __table_args__ = (UniqueConstraint("account_id", "txn_key", name="uq_fintxn_key"), Index("ix_fintxn_date", "account_id", "txn_date"))


class CreditReport(Base):
    __tablename__ = "credit_reports"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    bureau: Mapped[str] = mapped_column(String(16))
    score: Mapped[int | None] = mapped_column(Integer)
    control_number: Mapped[str] = mapped_column(String(32))
    blob_sha256: Mapped[str | None] = mapped_column(String(64))
    features: Mapped[dict[str, Any]] = mapped_column(JSON)
    pulled_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    retain_until: Mapped[datetime] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_cr_applicant", "applicant_id", "bureau", "pulled_at"), Index("ix_cr_retain", "retain_until"))


class Tradeline(Base):
    __tablename__ = "tradelines"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("credit_reports.id", ondelete="CASCADE"))
    lender: Mapped[str] = mapped_column(String(80))
    account_type: Mapped[str] = mapped_column(String(32))
    ownership: Mapped[str] = mapped_column(String(16))
    secured: Mapped[bool] = mapped_column(Boolean)
    sanctioned_paise: Mapped[int] = mapped_column(BigInteger)
    outstanding_paise: Mapped[int] = mapped_column(BigInteger)
    emi_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    opened_on: Mapped[date] = mapped_column(Date)
    closed_on: Mapped[date | None] = mapped_column(Date)
    dpd_grid: Mapped[list[str]] = mapped_column(JSON)  # newest first, 3-char codes
    max_dpd_12m: Mapped[int] = mapped_column(Integer, default=0)
    max_dpd_24m: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16))  # ACTIVE | CLOSED | WRITTEN_OFF | SETTLED

    __table_args__ = (Index("ix_tl_report", "report_id"),)


class BureauEnquiry(Base):
    __tablename__ = "bureau_enquiries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("credit_reports.id", ondelete="CASCADE"))
    enquired_on: Mapped[date] = mapped_column(Date)
    member: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(String(32))
    amount_paise: Mapped[int] = mapped_column(BigInteger)


class GstReturn(Base):
    __tablename__ = "gst_returns"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    gstin: Mapped[str] = mapped_column(String(15))
    period: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    form: Mapped[str] = mapped_column(String(8))
    taxable_turnover_paise: Mapped[int] = mapped_column(BigInteger)
    tax_paid_paise: Mapped[int] = mapped_column(BigInteger)
    filed_on: Mapped[date | None] = mapped_column(Date)
    due_on: Mapped[date] = mapped_column(Date)

    __table_args__ = (UniqueConstraint("gstin", "period", "form", name="uq_gst_period"),)


class TaxCredit(Base):
    __tablename__ = "tax_credits"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    applicant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    assessment_year: Mapped[str] = mapped_column(String(7))
    deductor_tan: Mapped[str] = mapped_column(String(10))
    deductor_name: Mapped[str] = mapped_column(String(120))
    section: Mapped[str] = mapped_column(String(8))
    amount_paid_paise: Mapped[int] = mapped_column(BigInteger)
    tds_paise: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (Index("ix_tax_applicant", "applicant_id", "assessment_year"),
                      UniqueConstraint("applicant_id", "assessment_year", "deductor_tan", "section", name="uq_tax_row"))


class ConnectorBlob(Base):
    """Encrypted raw payloads (FI data, bureau report) kept for audit until data life ends."""

    __tablename__ = "connector_payloads"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    consent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("data_consents.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    blob_sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
    retain_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
