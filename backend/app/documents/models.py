"""Document tables (Feature 2). See docs/02 §6."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime
from app.intake.models import new_id


class Blob(Base):
    """Content-addressed, encrypted file. Same bytes are stored once; ``refs`` counts users."""

    __tablename__ = "blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
    media_type: Mapped[str] = mapped_column(String(64))
    refs: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    applicant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicants.id", ondelete="CASCADE"))
    checklist_code: Mapped[str] = mapped_column(String(40))
    detected_type: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16), default="UPLOAD")
    original_name: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    page_count: Mapped[int] = mapped_column(Integer, default=1)
    upload_sha256: Mapped[str] = mapped_column(String(64))
    # original (sanitised) file; NULL for Aadhaar documents, which keep only masked page images
    blob_sha256: Mapped[str | None] = mapped_column(String(64))
    # encrypted original kept only until the worker has processed it
    incoming_sha256: Mapped[str | None] = mapped_column(String(64))
    pdf_info: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    message: Mapped[str | None] = mapped_column(String(300))
    extractor_version: Mapped[str | None] = mapped_column(String(32))
    processing_ms: Mapped[int | None] = mapped_column(Integer)
    uploaded_by: Mapped[str] = mapped_column(String(64))
    retain_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        Index("ix_doc_app_code", "application_id", "checklist_code"),
        Index("ix_doc_upload_sha", "upload_sha256"),
        Index("ix_doc_app_updated", "application_id", "updated_at"),
        Index("ix_doc_retain", "retain_until", sqlite_where=text("retain_until IS NOT NULL"),
              postgresql_where=text("retain_until IS NOT NULL")),
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    page_no: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(16))  # TEXT_LAYER | OCR | NONE
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    text_enc: Mapped[str | None] = mapped_column(Text)  # page text, encrypted (contains personal data)
    mean_confidence: Mapped[float | None] = mapped_column(Float)
    # 64-bit dHash split into four 16-bit bands for multi-index near-duplicate search
    dhash: Mapped[int | None] = mapped_column(BigInteger)
    band0: Mapped[int | None] = mapped_column(Integer)
    band1: Mapped[int | None] = mapped_column(Integer)
    band2: Mapped[int | None] = mapped_column(Integer)
    band3: Mapped[int | None] = mapped_column(Integer)
    image_sha256: Mapped[str | None] = mapped_column(String(64))  # masked rendition (Aadhaar) or None

    __table_args__ = (
        Index("ix_page_doc", "document_id", "page_no", unique=True),
        Index("ix_page_band0", "band0"), Index("ix_page_band1", "band1"),
        Index("ix_page_band2", "band2"), Index("ix_page_band3", "band3"),
    )


class DocumentField(Base):
    __tablename__ = "document_fields"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(48))
    value: Mapped[str | None] = mapped_column(Text)       # plain for non-sensitive values
    value_enc: Mapped[str | None] = mapped_column(Text)   # AES-GCM for sensitive values (PAN, account no…)
    display: Mapped[str | None] = mapped_column(String(200))  # masked / formatted for screens
    confidence: Mapped[float] = mapped_column(Float)
    page_no: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[list[float] | None] = mapped_column(JSON)  # [x0, y0, x1, y1] as fractions of the page
    source: Mapped[str] = mapped_column(String(16))
    corrected_by: Mapped[str | None] = mapped_column(String(64))
    original_display: Mapped[str | None] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_field_doc_name", "document_id", "name", unique=True),)


class DocumentFlag(Base):
    __tablename__ = "document_flags"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))
    message: Mapped[str] = mapped_column(String(400))
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (Index("ix_flag_doc", "document_id"), Index("ix_flag_code", "code"))


class BankTransaction(Base):
    __tablename__ = "bank_transactions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    row_no: Mapped[int] = mapped_column(Integer)
    txn_date: Mapped[str] = mapped_column(String(10))  # ISO date
    narration: Mapped[str] = mapped_column(String(300))
    debit_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    credit_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    balance_paise: Mapped[int | None] = mapped_column(BigInteger)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (Index("ix_txn_doc_row", "document_id", "row_no", unique=True),)


class Job(Base):
    """Work queue with leases: a crashed worker's job is picked up again after the lease expires."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32))
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # non-document jobs (e.g. AA fetch)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED")  # QUEUED | RUNNING | DONE | FAILED
    priority: Mapped[int] = mapped_column(Integer, default=5)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    leased_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (
        Index("ix_job_queued", "priority", "created_at", sqlite_where=text("status = 'QUEUED'"),
              postgresql_where=text("status = 'QUEUED'")),
        Index("ix_job_running", "leased_until", sqlite_where=text("status = 'RUNNING'"),
              postgresql_where=text("status = 'RUNNING'")),
    )
