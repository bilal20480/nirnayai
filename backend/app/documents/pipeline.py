"""Processing pipeline for one uploaded document (runs in the worker process).

Order is chosen so cheap checks run before expensive ones:
quality gate (ms) → text layer (ms) → OCR only where needed (~1 s/page) → classify
(one Aho-Corasick pass) → extract → mask Aadhaar → authenticity → duplicates → cross-check
→ one short write transaction. OCR happens outside any DB transaction, so the database is
never locked while the CPU is busy.
"""

from __future__ import annotations

import io
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from PIL import Image
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.crypto import BlindIndexer, Cipher
from app.core.db import Database
from app.core.time import utcnow
from app.documents import checks, dedupe, masking
from app.documents.classify import classify
from app.documents.enums import (
    BLOCKING_SEVERITIES,
    LENIENT_TYPES,
    DocStatus,
    DocType,
    FieldSource,
    FlagCode,
    Severity,
    accepted_for,
)
from app.documents.extract import EXTRACTOR_VERSION, Extraction, FlagSpec, extract, find_aadhaar
from app.documents.filecheck import PDF
from app.documents.layout import Page
from app.documents.models import BankTransaction, Blob, Document, DocumentField, DocumentFlag, DocumentPage
from app.documents.ocr import OcrEngine, printable_chars, read_image, read_pdf, render_pages
from app.documents.quality import assess
from app.documents.storage import BlobStore
from app.events.outbox import emit
from app.intake.models import Applicant, Application
from app.vault.aadhaar_vault import AadhaarVault

log = logging.getLogger("nirnay.pipeline")

REVIEW_CONFIDENCE = 0.85
IDENTITY_TYPES = frozenset({DocType.PAN_CARD, DocType.AADHAAR, DocType.PASSPORT, DocType.VOTER_ID,
                            DocType.DRIVING_LICENCE, DocType.PHOTO})
TYPE_LABEL = {
    DocType.PAN_CARD: "a PAN card", DocType.AADHAAR: "an Aadhaar card", DocType.PASSPORT: "a passport",
    DocType.VOTER_ID: "a voter ID", DocType.DRIVING_LICENCE: "a driving licence", DocType.PHOTO: "a photo",
    DocType.SALARY_SLIP: "a salary slip", DocType.FORM_16: "a Form 16", DocType.ITR: "an income tax return",
    DocType.BANK_STATEMENT: "a bank statement", DocType.LOAN_STATEMENT: "a loan statement",
    DocType.GST_RETURN: "a GST return", DocType.PROPERTY_DOC: "a property document", DocType.OTHER: "this document",
}


@dataclass
class PipelineDeps:
    db: Database
    blobs: BlobStore
    cipher: Cipher
    indexer: BlindIndexer
    vault: AadhaarVault
    ocr: OcrEngine
    settings: Settings


def store_blob(s, blobs: BlobStore, data: bytes, media_type: str) -> str:
    """Write (dedupe) and count a reference. O(log n) + O(bytes)."""
    sha = blobs.put(data)
    existing = s.get(Blob, sha)
    if existing:
        existing.refs += 1
    else:
        s.add(Blob(sha256=sha, size=len(data), media_type=media_type, refs=1))
    return sha


def release_blob(s, blobs: BlobStore, sha: str | None) -> None:
    if not sha:
        return
    row = s.get(Blob, sha)
    if row is None:
        return
    row.refs -= 1
    if row.refs <= 0:
        s.delete(row)
        blobs.delete(sha)


class Pipeline:
    def __init__(self, deps: PipelineDeps) -> None:
        self.d = deps

    # ------------------------------------------------------------------ entry point
    def process(self, document_id: uuid.UUID) -> str:
        t0 = time.perf_counter()
        with self.d.db.session() as s:
            doc = s.get(Document, document_id)
            if doc is None or doc.status == DocStatus.DELETED.value:
                return "skipped"
            doc.status = DocStatus.PROCESSING.value
            doc.updated_at = utcnow()
            info = dict(doc.pdf_info or {})
            code, media, incoming = doc.checklist_code, doc.media_type, doc.incoming_sha256
            application_id, applicant_id = doc.application_id, doc.applicant_id
        data = self.d.blobs.get(incoming) if incoming else b""
        expected = accepted_for(code)

        # 1. text: quality gate (images) → text layer / OCR
        quality: dict[str, Any] | None = None
        images: list[Image.Image | None]
        if media == PDF:
            pages, images = read_pdf(data, self.d.ocr, self.d.settings.ocr_max_side_px)
        else:
            img = Image.open(io.BytesIO(data)).convert("RGB")
            q = assess(img)
            quality = q.as_dict()
            if not q.ok:
                return self._reject(document_id, q.message or "Please retake the photo.", FlagCode.LOW_QUALITY,
                                    quality=quality, started=t0)
            pages, images = [read_image(img, self.d.ocr)], [img]
        chars = sum(printable_chars(p.boxes) for p in pages)
        if chars < 15 and DocType.PHOTO not in expected:
            return self._reject(document_id, "We could not read any text. Retake the photo in good light with the whole "
                                "document in the frame, or upload the PDF.", FlagCode.LOW_QUALITY, quality=quality, started=t0)

        # 2. which document is it?
        text = "\n".join(p.text for p in pages)
        cls = classify(text, printable_chars=chars)
        flags: list[FlagSpec] = []
        use = cls.doc_type
        if cls.doc_type not in expected:
            lenient = expected <= LENIENT_TYPES or (expected & LENIENT_TYPES and len(expected) > 1)
            if cls.doc_type in (DocType.OTHER,):
                specific = [t for t in expected if t not in LENIENT_TYPES]
                use = specific[0] if len(specific) == 1 else DocType.OTHER
                if specific:
                    flags.append(FlagSpec(FlagCode.WRONG_DOCUMENT_TYPE, Severity.MEDIUM,
                                          "We could not confirm the document type automatically. An underwriter will check it."))
            elif lenient and cls.doc_type not in IDENTITY_TYPES:
                use = cls.doc_type
            else:
                want = " or ".join(sorted({TYPE_LABEL[t] for t in expected if t not in LENIENT_TYPES})) or "the requested document"
                return self._reject(document_id, f"This looks like {TYPE_LABEL[cls.doc_type]}, not {want}. "
                                    "Please upload the right document.", FlagCode.WRONG_DOCUMENT_TYPE,
                                    detected=cls.doc_type, quality=quality, started=t0)

        # 3. fields
        months = 12 if code.endswith("12M") else 6
        ex = extract(use, pages, months_required=months)
        flags.extend(ex.flags)
        missing = ex.missing()
        if missing:
            flags.append(FlagSpec(FlagCode.MISSING_FIELDS, Severity.MEDIUM,
                                  "Could not read: " + ", ".join(m.replace("_", " ") for m in missing) + ".", {"fields": missing}))

        # 4. Aadhaar anywhere in the document → store only masked page images (fail closed)
        aadhaar = ex.secrets.get("aadhaar") or find_aadhaar(text)
        page_images: dict[int, bytes] = {}
        if aadhaar:
            ex.secrets["aadhaar"] = aadhaar
            rendered = images
            if media == PDF and any(i is None for i in images):
                rendered = render_pages(data, self.d.settings.ocr_max_side_px)
            for page, img in zip(pages, rendered):
                if img is None:
                    continue
                page_has_number = aadhaar[:4] in page.text.replace(" ", "") or find_aadhaar(page.text) == aadhaar
                rects = masking.mask_rects(page, aadhaar, img.width, img.height) if page_has_number else []
                if page_has_number and not rects:
                    flags.append(FlagSpec(FlagCode.MISSING_FIELDS, Severity.MEDIUM,
                                          f"Page {page.page_no} was not stored because the Aadhaar number could not be masked safely."))
                    continue
                masked = masking.apply(img, rects + masking.qr_rects(img))
                buf = io.BytesIO()
                masked.save(buf, "PNG", optimize=True)
                page_images[page.page_no] = buf.getvalue()

        # 5. authenticity (PDF metadata, signatures)
        flags.extend(checks.authenticity(info if media == PDF else None, use, ex))

        # 6. perceptual hash of page 1 (rendered small if it came from a text layer)
        first_img = images[0] if images and images[0] is not None else None
        if first_img is None and media == PDF:
            first_img = render_pages(data, 600, only=1)[0]
        if aadhaar and 1 in page_images:
            first_img = Image.open(io.BytesIO(page_images[1]))
        h = dedupe.dhash64(first_img) if first_img is not None else None

        return self._finish(document_id, application_id, applicant_id, data, media, pages, use, cls.doc_type, ex,
                            flags, page_images, aadhaar, h, quality, t0)

    # ------------------------------------------------------------------ persistence
    def _reject(self, document_id: uuid.UUID, message: str, code: FlagCode, *, detected: DocType | None = None,
                quality: dict | None = None, started: float) -> str:
        with self.d.db.session() as s:
            doc = s.get(Document, document_id)
            if doc is None or doc.status == DocStatus.DELETED.value:
                return "skipped"
            s.add(DocumentFlag(document_id=doc.id, code=code.value, severity=Severity.HIGH.value, message=message))
            doc.status, doc.message, doc.quality = DocStatus.REJECTED.value, message, quality
            doc.detected_type = detected.value if detected else doc.detected_type
            doc.processed_at = doc.updated_at = utcnow()
            doc.processing_ms = int((time.perf_counter() - started) * 1000)
            doc.extractor_version = EXTRACTOR_VERSION
            release_blob(s, self.d.blobs, doc.incoming_sha256)
            doc.incoming_sha256 = None
            emit(s, "document.rejected", doc.application_id, self._event(doc))
        return DocStatus.REJECTED.value

    @staticmethod
    def _event(doc: Document) -> dict[str, Any]:
        return {"document_id": str(doc.id), "application_id": str(doc.application_id), "checklist_code": doc.checklist_code,
                "status": doc.status, "detected_type": doc.detected_type}

    def _finish(self, document_id, application_id, applicant_id, data: bytes, media: str, pages: list[Page],
                use: DocType, detected: DocType, ex: Extraction, flags: list[FlagSpec], page_images: dict[int, bytes],
                aadhaar: str | None, h: int | None, quality: dict | None, started: float) -> str:
        vault_hmac = None
        with self.d.db.session() as s:
            doc = s.get(Document, document_id)
            if doc is None or doc.status == DocStatus.DELETED.value:
                return "skipped"
            app = s.get(Application, application_id)
            applicant = s.get(Applicant, applicant_id) if applicant_id else None
            if applicant is not None and applicant.aadhaar_ref and aadhaar:
                vault_hmac = self.d.vault.number_hmac(applicant.aadhaar_ref)

            # duplicates across applications
            for other in dedupe.exact_reuse(s, doc.upload_sha256, application_id):
                flags.append(FlagSpec(FlagCode.DOCUMENT_REUSED, Severity.HIGH,
                                      "The same file was uploaded in another application.", {"other_document_id": str(other.id)}))
                break
            if h is not None and not any(f.code == FlagCode.DOCUMENT_REUSED for f in flags):
                page1_text = pages[0].text if pages else ""
                for other, dist in dedupe.near_duplicates(s, self.d.cipher, h, page1_text, application_id)[:1]:
                    flags.append(FlagSpec(FlagCode.DOCUMENT_REUSED, Severity.HIGH,
                                          "A near-identical copy of this document is in another application.",
                                          {"other_document_id": str(other.id), "hamming_bits": dist}))
            if app is not None:
                flags.extend(checks.cross_check(ex, use, applicant, app, self.d.indexer, vault_hmac))

            # storage: Aadhaar documents keep only masked page images, everything else the file
            if aadhaar:
                doc.blob_sha256 = None
            else:
                doc.blob_sha256 = store_blob(s, self.d.blobs, data, media)
            release_blob(s, self.d.blobs, doc.incoming_sha256)
            doc.incoming_sha256 = None

            # pages
            s.query(DocumentPage).filter(DocumentPage.document_id == doc.id).delete()
            for i, p in enumerate(pages):
                text = masking.mask_text(p.text, aadhaar) if aadhaar else p.text
                ph = h if i == 0 else None
                bands = dedupe.bands(ph) if ph is not None else (None, None, None, None)
                img_sha = store_blob(s, self.d.blobs, page_images[p.page_no], "image/png") if p.page_no in page_images else None
                s.add(DocumentPage(
                    document_id=doc.id, page_no=p.page_no, method=p.method, width=int(p.width), height=int(p.height),
                    text_enc=self.d.cipher.encrypt(text) if text else None, mean_confidence=p.mean_confidence,
                    dhash=dedupe.to_signed(ph) if ph is not None else None,
                    band0=bands[0], band1=bands[1], band2=bands[2], band3=bands[3], image_sha256=img_sha,
                ))
            # fields, flags, transactions
            s.query(DocumentField).filter(DocumentField.document_id == doc.id).delete()
            s.query(DocumentFlag).filter(DocumentFlag.document_id == doc.id).delete()
            s.query(BankTransaction).filter(BankTransaction.document_id == doc.id).delete()
            source = FieldSource.OCR if any(p.method == "OCR" for p in pages) else FieldSource.TEXT_LAYER
            for f in ex.fields.values():
                s.add(DocumentField(
                    document_id=doc.id, name=f.name,
                    value=None if f.sensitive else f.value, value_enc=self.d.cipher.encrypt(f.value) if f.sensitive else None,
                    display=(f.display or f.value)[:200], confidence=f.confidence, page_no=f.page_no, bbox=f.bbox,
                    source=source.value,
                ))
            for fl in flags:
                s.add(DocumentFlag(document_id=doc.id, code=fl.code.value, severity=fl.severity.value, message=fl.message[:400], detail=fl.detail))
            for t in ex.transactions:
                s.add(BankTransaction(document_id=doc.id, row_no=t.row_no, txn_date=t.date, narration=t.narration,
                                      debit_paise=t.debit, credit_paise=t.credit, balance_paise=t.balance, reconciled=t.reconciled))

            blocking = [f for f in flags if f.severity in BLOCKING_SEVERITIES]
            low = [f.name for f in ex.fields.values() if f.confidence < REVIEW_CONFIDENCE]
            status = DocStatus.NEEDS_REVIEW if (blocking or low) else DocStatus.VERIFIED
            doc.status = status.value
            doc.detected_type = use.value if detected == DocType.OTHER else detected.value
            doc.page_count = len(pages)
            doc.summary = {**ex.summary, "low_confidence": low, "ocr_pages": sum(p.method == "OCR" for p in pages)}
            doc.quality = quality
            doc.message = (blocking[0].message if blocking else
                           "Please confirm the highlighted details." if low else "Checked: the details look right.")[:300]
            doc.extractor_version = EXTRACTOR_VERSION
            doc.processed_at = doc.updated_at = utcnow()
            doc.processing_ms = int((time.perf_counter() - started) * 1000)
            emit(s, "document.processed", doc.application_id, self._event(doc))
            return doc.status

    # ------------------------------------------------------------------ retention
    def purge_expired(self) -> int:
        """Delete documents whose retention period has ended (PMLA / DPDP). O(log n + k)."""
        now = utcnow()
        with self.d.db.session() as s:
            docs = s.scalars(select(Document).where(Document.retain_until.is_not(None), Document.retain_until < now).limit(500)).all()
            for doc in docs:
                for sha in [doc.blob_sha256, doc.incoming_sha256, *s.scalars(
                        select(DocumentPage.image_sha256).where(DocumentPage.document_id == doc.id))]:
                    release_blob(s, self.d.blobs, sha)
                s.delete(doc)
            return len(docs)

    def set_retention(self, application_id: str, days: int) -> None:
        from datetime import timedelta
        with self.d.db.session() as s:
            s.execute(update(Document).where(Document.application_id == uuid.UUID(application_id), Document.retain_until.is_(None))
                      .values(retain_until=utcnow() + timedelta(days=days)))
