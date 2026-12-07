"""Aadhaar Data Vault (UIDAI Circular 14 of 2025).

* Lives in its **own database** (separate engine/file; a separate, network-isolated DB in
  production) so the loan database never contains a full Aadhaar number.
* Numbers are AES-256-GCM encrypted with a vault-only key (an HSM/KMS in production).
* Business systems only see a random reference token (``ref``) plus the last 4 digits.
* ``number_hmac`` (unique) maps the same Aadhaar to the same ref: O(log n) lookup, so a
  number is stored once no matter how many applications use it.
* ``reveal`` exists for the KYC feature only and is the single place to audit.
"""

from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import BlindIndexer, Cipher
from app.core.db import Database, VaultBase
from app.core.time import utcnow
from app.core.types import UTCDateTime


class VaultEntry(VaultBase):
    __tablename__ = "aadhaar_vault"

    ref: Mapped[str] = mapped_column(String(40), primary_key=True)
    number_hmac: Mapped[str] = mapped_column(String(64), unique=True)
    cipher: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AadhaarVault:
    def __init__(self, db: Database, key: bytes, hmac_key: bytes) -> None:
        self._db = db
        self._cipher = Cipher(key, associated_data=b"nirnay:aadhaar-vault:v1")
        self._index = BlindIndexer(hmac_key)

    def create_schema(self) -> None:
        VaultBase.metadata.create_all(self._db.engine)

    def store(self, aadhaar_number: str) -> str:
        """Store a validated 12-digit number; returns its reference token (idempotent)."""
        digest = self._index.index(aadhaar_number, purpose="aadhaar")
        with self._db.session() as s:
            existing = s.scalar(select(VaultEntry.ref).where(VaultEntry.number_hmac == digest))
            if existing:
                return existing
        ref = "adv_" + secrets.token_urlsafe(18)
        try:
            with self._db.session() as s:
                s.add(VaultEntry(ref=ref, number_hmac=digest, cipher=self._cipher.encrypt(aadhaar_number)))
        except IntegrityError:  # another request stored the same number at the same moment
            with self._db.session() as s:
                return s.scalar(select(VaultEntry.ref).where(VaultEntry.number_hmac == digest))  # type: ignore[return-value]
        return ref

    def number_hmac(self, ref: str) -> str | None:
        """Blind index of the stored number: lets callers compare an Aadhaar read from a
        document with the application's Aadhaar without decrypting either."""
        with self._db.session() as s:
            entry = s.get(VaultEntry, ref)
            return entry.number_hmac if entry else None

    def reveal(self, ref: str) -> str | None:
        with self._db.session() as s:
            entry = s.get(VaultEntry, ref)
            return self._cipher.decrypt(entry.cipher) if entry else None
