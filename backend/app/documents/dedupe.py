"""Duplicate documents across applications.

* Exact: same SHA-256 of the uploaded bytes → index lookup, O(log n).
* Near-duplicate: 64-bit dHash per page, split into four 16-bit bands, each indexed.
  Two hashes within 3 bits of each other must share at least one identical band
  (pigeonhole), so a lookup is 4 index probes + a few candidates: O(log n + c) instead of
  comparing against every stored page (O(n)).
  Documents of the same template (two different PAN cards) can hash close together, so a
  hash candidate is only reported when the page text also matches (rapidfuzz ≥ 90).
"""

from __future__ import annotations

import uuid

import imagehash
from PIL import Image
from rapidfuzz import fuzz
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.crypto import Cipher
from app.documents.enums import DocStatus
from app.documents.models import Document, DocumentPage

MAX_BITS = 3
_MASK64 = (1 << 64) - 1


def dhash64(image: Image.Image) -> int:
    return int(str(imagehash.dhash(image)), 16)


def to_signed(h: int) -> int:
    """SQLite/Postgres BIGINT is signed; store the same 64 bits as a signed number."""
    return h - (1 << 64) if h >= (1 << 63) else h


def to_unsigned(h: int) -> int:
    return h & _MASK64


def bands(h: int) -> tuple[int, int, int, int]:
    u = to_unsigned(h)
    return (u >> 48) & 0xFFFF, (u >> 32) & 0xFFFF, (u >> 16) & 0xFFFF, u & 0xFFFF


def hamming(a: int, b: int) -> int:
    return (to_unsigned(a) ^ to_unsigned(b)).bit_count()


def exact_reuse(s: Session, upload_sha: str, application_id: uuid.UUID) -> list[Document]:
    return list(s.scalars(select(Document).where(
        Document.upload_sha256 == upload_sha, Document.application_id != application_id,
        Document.status != DocStatus.DELETED.value)).all())


def near_duplicates(s: Session, cipher: Cipher, h: int, text: str, application_id: uuid.UUID) -> list[tuple[Document, int]]:
    b = bands(h)
    rows = s.execute(
        select(DocumentPage, Document)
        .join(Document, Document.id == DocumentPage.document_id)
        .where(or_(DocumentPage.band0 == b[0], DocumentPage.band1 == b[1], DocumentPage.band2 == b[2], DocumentPage.band3 == b[3]))
        .where(Document.application_id != application_id, Document.status != DocStatus.DELETED.value)
        .limit(200)
    ).all()
    out: dict[uuid.UUID, tuple[Document, int]] = {}
    for page, doc in rows:
        if page.dhash is None:
            continue
        dist = hamming(page.dhash, to_signed(h))
        if dist > MAX_BITS:
            continue
        other = cipher.decrypt(page.text_enc) if page.text_enc else ""
        if len(text) > 20 and len(other) > 20 and fuzz.ratio(text, other) < 90:
            continue  # same template, different content
        if doc.id not in out or dist < out[doc.id][1]:
            out[doc.id] = (doc, dist)
    return list(out.values())
