"""Feature 14 table: the sanction package (KFS + letter + PDF) and its signature (docs/14 §3)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.time import utcnow
from app.core.types import UTCDateTime


class SanctionPackage(Base):
    __tablename__ = "sanction_packages"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    decision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("credit_decisions.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10))          # ISSUED | SIGNED | EXITED | EXPIRED
    document: Mapped[dict[str, Any]] = mapped_column(JSON)   # {"kfs": …, "letter": …}
    pdf: Mapped[bytes] = mapped_column(LargeBinary)
    pdf_sha256: Mapped[str] = mapped_column(String(64))
    terms_sha256: Mapped[str] = mapped_column(String(64))    # the accepted offer's hash (Feature 13)
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    valid_until: Mapped[datetime] = mapped_column(UTCDateTime)
    signed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    signature: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    cooling_off_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    exited_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (Index("ix_sanction_issued", "issued_at"), Index("ix_sanction_status", "status", "issued_at"))
