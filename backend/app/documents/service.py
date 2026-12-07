"""Document use-cases for the API: upload, progress, detail, page images, corrections, delete."""

from __future__ import annotations

import hashlib
import io
import re
import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select

from app.core.auth import Principal
from app.core.config import Settings
from app.core.crypto import BlindIndexer, Cipher
from app.core.db import Database
from app.core.errors import ApiError, Conflict, Forbidden, NotFound, Unprocessable, VersionConflict
from app.core.time import utcnow
from app.documents import checks
from app.documents.enums import (
    ACTIVE_STATUSES,
    BLOCKING_SEVERITIES,
    DocStatus,
    DocType,
    FieldSource,
    FlagCode,
    Severity,
    priority_for,
)
from app.documents.extract import Extraction, Field
from app.documents.filecheck import PDF, UploadRejected, inspect_pdf, sanitize_image, sniff
from app.documents.models import BankTransaction, Document, DocumentField, DocumentFlag, DocumentPage, Job
from app.documents.ocr import render_pages
from app.documents.pipeline import release_blob, store_blob
from app.documents.storage import BlobStore
from app.events.outbox import emit
from app.intake import validators as V
from app.intake.enums import ApplicationStatus
from app.intake.models import Applicant, Application

# Fraud signals are for underwriters only: telling an applicant exactly what was detected
# would help them refine a forgery. Borrowers see a neutral message instead.
STAFF_ONLY_FLAGS = frozenset({"BALANCE_MISMATCH", "EDITED_PDF", "MODIFIED_AFTER_PERIOD", "INCREMENTAL_UPDATES",
                              "SIGNATURE_INVALID", "SIGNATURE_VALID", "DOCUMENT_REUSED"})
NEUTRAL_REVIEW = "Our team will review this document. No action is needed from you right now."
UPLOAD_STATUSES = frozenset({ApplicationStatus.SUBMITTED.value, ApplicationStatus.IN_PROCESSING.value})
# how many documents satisfy a checklist item
REQUIRED_COUNT = {"SALARY_SLIPS_3M": 3, "FORM_16_2Y": 2, "ITR_3Y": 3}
CROSS_CHECK_CODES = {FlagCode.PAN_MISMATCH, FlagCode.NAME_MISMATCH, FlagCode.DOB_MISMATCH}


class UploadError(ApiError):
    status, code, title = 422, "upload_rejected", "This file cannot be used"


def _validate_field(name: str, value: str) -> str:
    """Borrower corrections go through the same validators as the application form."""
    v = value.strip()
    if name in ("pan", "employee_pan"):
        return V.validate_individual_pan(v)
    if name in ("dob", "expiry", "document_date", "period_from", "period_to"):
        return date.fromisoformat(v).isoformat()
    if name in ("gross_pay", "net_pay", "total_deductions", "gross_salary", "tds", "gross_total_income", "total_income",
                "tax_paid", "opening_balance", "closing_balance", "emi", "outstanding", "taxable_value"):
        if not re.fullmatch(r"\d{1,12}(\.\d{1,2})?", v.replace(",", "")):
            raise ValueError("Enter an amount in rupees, e.g. 150000 or 150000.50")
        return v.replace(",", "")
    if name == "name" or name == "father_name":
        return V.normalise_name(v).upper()
    if name == "ifsc":
        return V.normalise_ifsc(v)
    if name == "gstin":
        return V.normalise_gstin(v)
    if name == "month":
        if not re.fullmatch(r"\d{4}-\d{2}", v):
            raise ValueError("Use the format YYYY-MM, e.g. 2026-10")
        return v
    if not v or len(v) > 200:
        raise ValueError("Enter a value (max 200 characters).")
    return v


class DocumentService:
    def __init__(self, db: Database, blobs: BlobStore, cipher: Cipher, indexer: BlindIndexer, settings: Settings, intake) -> None:
        self.db, self.blobs, self.cipher, self.indexer, self.settings, self.intake = db, blobs, cipher, indexer, settings, intake

    # ------------------------------------------------------------------ access
    def _app(self, s, app_id: uuid.UUID, p: Principal) -> Application:
        app = s.get(Application, app_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Application not found.")
        return app

    def _doc(self, s, doc_id: uuid.UUID, p: Principal) -> tuple[Document, Application]:
        doc = s.get(Document, doc_id)
        if doc is None or doc.status == DocStatus.DELETED.value:
            raise NotFound("Document not found.")
        return doc, self._app(s, doc.application_id, p)

    # ------------------------------------------------------------------ upload
    def upload(self, p: Principal, app_id: uuid.UUID, *, checklist_code: str, applicant_id: uuid.UUID | None,
               filename: str, data: bytes, upload_sha: str, password: str | None) -> tuple[dict[str, Any], bool]:
        """Validate synchronously, store the (encrypted) original, queue processing.
        Returns (document, created). Re-uploading identical bytes for the same item returns
        the existing document instead of creating a duplicate (natural idempotency)."""
        with self.db.session() as s:
            app = self._app(s, app_id, p)
            if app.status not in UPLOAD_STATUSES:
                raise Conflict("Documents can be uploaded after the application is submitted and while it is open.")
            item = self._checklist_item(app, checklist_code, applicant_id)
            existing = s.scalar(select(Document).where(
                Document.application_id == app.id, Document.checklist_code == checklist_code,
                Document.applicant_id == applicant_id, Document.upload_sha256 == upload_sha,
                Document.status.in_([st.value for st in ACTIVE_STATUSES])))
            if existing:
                return self.present(s, existing, p), False
            active = s.scalar(select(func.count()).select_from(Document).where(
                Document.application_id == app.id, Document.checklist_code == checklist_code,
                Document.applicant_id == applicant_id, Document.status.in_([st.value for st in ACTIVE_STATUSES])))
            if active >= REQUIRED_COUNT.get(checklist_code, 1) + 3:
                raise Conflict("Too many files for this item. Remove one before adding another.")

        try:
            media = sniff(data[:16])
            info = None
            pages = 1
            if media == PDF:
                pdf_info, data = inspect_pdf(data, password, self.settings.max_pdf_pages)
                info, pages = pdf_info.as_dict(), pdf_info.pages
            else:
                data, media, _, _ = sanitize_image(data, media, self.settings.max_image_megapixels)
        except UploadRejected as exc:
            field = "password" if exc.code in ("password_required", "wrong_password") else "file"
            raise UploadError(str(exc), errors=[{"field": field, "message": str(exc)}], extra={"reason": exc.code}) from exc

        with self.db.session() as s:
            app = self._app(s, app_id, p)
            incoming = store_blob(s, self.blobs, data, media)
            doc = Document(
                application_id=app.id, applicant_id=applicant_id, checklist_code=checklist_code,
                status=DocStatus.QUEUED.value, original_name=(filename or "upload")[:200], media_type=media,
                size=len(data), page_count=pages, upload_sha256=upload_sha, incoming_sha256=incoming,
                pdf_info=info, uploaded_by=p.user_id, message="Waiting to be checked…",
            )
            s.add(doc)
            s.flush()
            s.add(Job(kind="process_document", document_id=doc.id, priority=priority_for(checklist_code)))
            emit(s, "document.uploaded", app.id, {"document_id": str(doc.id), "application_id": str(app.id),
                                                  "checklist_code": checklist_code, "item": item["label"]})
            s.flush()
            return self.present(s, doc, p), True

    @staticmethod
    def _checklist_item(app: Application, code: str, applicant_id: uuid.UUID | None) -> dict[str, Any]:
        for item in app.checklist or []:
            if item["code"] != code:
                continue
            if item["scope"] == "CASE" and applicant_id is None:
                return item
            if item["scope"] == "APPLICANT" and applicant_id is not None and item["applicant_id"] == str(applicant_id):
                return item
        raise Unprocessable("This document is not on the checklist for this application.",
                            errors=[{"field": "checklist_code", "message": "Choose an item from the document checklist."}])

    # ------------------------------------------------------------------ progress
    def progress(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = self._app(s, app_id, p)
            docs = s.scalars(select(Document).where(Document.application_id == app.id, Document.status != DocStatus.DELETED.value)
                             .order_by(Document.created_at)).all()
            flags = self._flags_by_doc(s, [d.id for d in docs])
            by_item: dict[tuple[str, str | None], list[Document]] = {}
            for d in docs:
                by_item.setdefault((d.checklist_code, str(d.applicant_id) if d.applicant_id else None), []).append(d)
            items = []
            for it in app.checklist or []:
                key = (it["code"], it["applicant_id"])
                ds = by_item.get(key, [])
                items.append({**it, **self._item_status(it["code"], ds), "documents": [self.summary(d, flags.get(d.id, []), p.is_staff) for d in ds]})
            done = sum(1 for i in items if i["status"] == "VERIFIED")
            return {"application_id": str(app.id), "items": items, "verified": done, "total": len(items),
                    "complete": done == len(items) and len(items) > 0}

    @staticmethod
    def _item_status(code: str, docs: list[Document]) -> dict[str, Any]:
        need = REQUIRED_COUNT.get(code, 1)
        usable = [d for d in docs if d.status in (DocStatus.VERIFIED.value, DocStatus.NEEDS_REVIEW.value)]
        verified = [d for d in docs if d.status == DocStatus.VERIFIED.value]
        months = sorted({(d.summary or {}).get("month") or (d.summary or {}).get("assessment_year") for d in usable} - {None})
        count = len(months) if code in REQUIRED_COUNT and months else len(usable)
        if not docs or all(d.status in (DocStatus.REJECTED.value, DocStatus.FAILED.value) for d in docs):
            status = "ACTION_NEEDED" if docs else "PENDING"
        elif any(d.status in (DocStatus.QUEUED.value, DocStatus.PROCESSING.value) for d in docs):
            status = "PROCESSING"
        elif len(verified) >= need and count >= need:
            status = "VERIFIED"
        elif any(d.status == DocStatus.NEEDS_REVIEW.value for d in docs):
            status = "NEEDS_REVIEW"
        else:
            status = "INCOMPLETE"
        return {"status": status, "required_count": need, "received_count": count, "periods": months}

    def progress_etag(self, app_id: uuid.UUID) -> str:
        """Cheap change marker for polling: O(log n + d) on ix_doc_app_updated."""
        with self.db.session() as s:
            latest, n = s.execute(select(func.max(Document.updated_at), func.count()).where(Document.application_id == app_id)).one()
        return f'"d{n}-{int(latest.timestamp() * 1000) if latest else 0}"'

    # ------------------------------------------------------------------ detail
    @staticmethod
    def _flags_by_doc(s, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[DocumentFlag]]:
        out: dict[uuid.UUID, list[DocumentFlag]] = {}
        if ids:
            for f in s.scalars(select(DocumentFlag).where(DocumentFlag.document_id.in_(ids))):
                out.setdefault(f.document_id, []).append(f)
        return out

    @staticmethod
    def summary(d: Document, flags: list[DocumentFlag], staff: bool = True) -> dict[str, Any]:
        message = d.message
        if not staff:
            hidden = [f for f in flags if f.code in STAFF_ONLY_FLAGS]
            flags = [f for f in flags if f.code not in STAFF_ONLY_FLAGS]
            visible_blocking = [f for f in flags if Severity(f.severity) in BLOCKING_SEVERITIES]
            if hidden and any(Severity(f.severity) in BLOCKING_SEVERITIES for f in hidden):
                message = visible_blocking[0].message if visible_blocking else NEUTRAL_REVIEW
        return {
            "id": str(d.id), "checklist_code": d.checklist_code, "applicant_id": str(d.applicant_id) if d.applicant_id else None,
            "status": d.status, "detected_type": d.detected_type, "original_name": d.original_name, "media_type": d.media_type,
            "size": d.size, "page_count": d.page_count, "message": message, "summary": d.summary,
            "flags": [{"code": f.code, "severity": f.severity, "message": f.message} for f in flags],
            "created_at": d.created_at.isoformat(), "processed_at": d.processed_at.isoformat() if d.processed_at else None,
            "processing_ms": d.processing_ms, "version": d.version,
        }

    def present(self, s, d: Document, p: Principal) -> dict[str, Any]:
        flags = self._flags_by_doc(s, [d.id]).get(d.id, [])
        if not p.is_staff:
            flags_for_view = [f for f in flags if f.code not in STAFF_ONLY_FLAGS]
        else:
            flags_for_view = flags
        fields = s.scalars(select(DocumentField).where(DocumentField.document_id == d.id).order_by(DocumentField.name)).all()
        pages = s.scalars(select(DocumentPage).where(DocumentPage.document_id == d.id).order_by(DocumentPage.page_no)).all()
        txns = s.scalars(select(BankTransaction).where(BankTransaction.document_id == d.id).order_by(BankTransaction.row_no).limit(500)).all()
        return {
            **self.summary(d, flags, p.is_staff),
            "flags": [{"code": f.code, "severity": f.severity, "message": f.message, "detail": f.detail if p.is_staff else None} for f in flags_for_view],
            "fields": [{"name": f.name, "display": f.display, "confidence": f.confidence, "page_no": f.page_no, "bbox": f.bbox,
                        "source": f.source, "corrected_by": f.corrected_by, "original_display": f.original_display,
                        "needs_review": f.confidence < 0.85 and f.source != FieldSource.USER.value} for f in fields],
            "pages": [{"page_no": pg.page_no, "method": pg.method, "mean_confidence": pg.mean_confidence} for pg in pages],
            "transactions": [{"row_no": t.row_no, "date": t.txn_date, "narration": t.narration, "debit": t.debit_paise / 100,
                              "credit": t.credit_paise / 100, "balance": (t.balance_paise or 0) / 100, "reconciled": t.reconciled}
                             for t in txns] if p.is_staff else [],
            "quality": d.quality,
            "pdf_info": ({k: v for k, v in (d.pdf_info or {}).items() if k != "signatures"} | {"signatures": (d.pdf_info or {}).get("signatures", [])})
            if p.is_staff and d.pdf_info else None,
            "masked_only": d.blob_sha256 is None and d.status not in (DocStatus.QUEUED.value, DocStatus.PROCESSING.value),
        }

    def get(self, p: Principal, doc_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            doc, _ = self._doc(s, doc_id, p)
            return self.present(s, doc, p)

    def page_image(self, p: Principal, doc_id: uuid.UUID, page_no: int) -> tuple[bytes, str]:
        """Streams only what is stored: masked renditions for Aadhaar documents, otherwise the
        sanitised original (PDF pages rendered on the fly at ~1240 px)."""
        with self.db.session() as s:
            doc, _ = self._doc(s, doc_id, p)
            page = s.scalar(select(DocumentPage).where(DocumentPage.document_id == doc.id, DocumentPage.page_no == page_no))
            if page is not None and page.image_sha256:
                return self.blobs.get(page.image_sha256), "image/png"
            if doc.blob_sha256 is None:
                raise NotFound("No viewable image is stored for this page.")
            data = self.blobs.get(doc.blob_sha256)
            media = doc.media_type
        if media == PDF:
            if not 1 <= page_no <= doc.page_count:
                raise NotFound("Page not found.")
            img = render_pages(data, 1600, only=page_no)[0]
            buf = io.BytesIO()
            img.save(buf, "PNG", optimize=True)
            return buf.getvalue(), "image/png"
        if page_no != 1:
            raise NotFound("Page not found.")
        return data, media

    # ------------------------------------------------------------------ corrections
    def correct_fields(self, p: Principal, doc_id: uuid.UUID, expected_version: int, values: dict[str, str]) -> dict[str, Any]:
        with self.db.session() as s:
            doc, app = self._doc(s, doc_id, p)
            if not p.is_staff and app.owner_id != p.user_id:
                raise Forbidden("You cannot change this document.")
            if doc.version != expected_version:
                raise VersionConflict("This document changed. Reload to see the latest details.", extra={"current_version": doc.version})
            if doc.status not in (DocStatus.VERIFIED.value, DocStatus.NEEDS_REVIEW.value):
                raise Conflict("Only checked documents can be corrected.")
            fields = {f.name: f for f in s.scalars(select(DocumentField).where(DocumentField.document_id == doc.id))}
            errors = []
            for name, raw in values.items():
                try:
                    clean = _validate_field(name, str(raw))
                except ValueError as exc:
                    errors.append({"field": name, "message": str(exc)})
                    continue
                f = fields.get(name)
                sensitive = name in ("pan", "employee_pan", "account_no", "passport_no", "epic_no", "dl_no", "loan_account")
                display = f"{clean[:5]}****{clean[-1]}" if name in ("pan", "employee_pan") else ("X" * (len(clean) - 4) + clean[-4:] if sensitive else clean)
                if f is None:
                    f = DocumentField(document_id=doc.id, name=name, confidence=1.0, source=FieldSource.USER.value)
                    s.add(f)
                    fields[name] = f
                else:
                    f.original_display = f.original_display or f.display
                f.value, f.value_enc = (None, self.cipher.encrypt(clean)) if sensitive else (clean, None)
                f.display, f.confidence, f.source, f.corrected_by, f.updated_at = display[:200], 1.0, FieldSource.USER.value, p.user_id, utcnow()
            if errors:
                raise Unprocessable("Some corrections are not valid.", errors=errors)
            self._recheck(s, doc, app, fields)
            s.add(DocumentFlag(document_id=doc.id, code=FlagCode.USER_CORRECTED.value, severity=Severity.INFO.value,
                               message=f"{len(values)} field(s) corrected by {p.user_id}: {', '.join(sorted(values))}."))
            doc.updated_at = utcnow()
            s.flush()
            emit(s, "document.corrected", doc.application_id, {"document_id": str(doc.id), "fields": sorted(values), "actor": p.user_id})
            return self.present(s, doc, p)

    def _recheck(self, s, doc: Document, app: Application, fields: dict[str, DocumentField]) -> None:
        """Re-run identity cross-checks on the corrected values and recompute the status."""
        ex = Extraction()
        for name, f in fields.items():
            value = self.cipher.decrypt(f.value_enc) if f.value_enc else (f.value or "")
            ex.fields[name] = Field(name, value, f.confidence)
        applicant = s.get(Applicant, doc.applicant_id) if doc.applicant_id else None
        new_flags = [fl for fl in checks.cross_check(ex, DocType(doc.detected_type or "OTHER"), applicant, app, self.indexer, None)
                     if fl.code in CROSS_CHECK_CODES]
        for old in s.scalars(select(DocumentFlag).where(DocumentFlag.document_id == doc.id)):
            if FlagCode(old.code) in CROSS_CHECK_CODES:
                s.delete(old)
            elif old.code == FlagCode.MISSING_FIELDS.value and old.detail and all(n in fields for n in old.detail.get("fields", [])):
                s.delete(old)
        for fl in new_flags:
            s.add(DocumentFlag(document_id=doc.id, code=fl.code.value, severity=fl.severity.value, message=fl.message, detail=fl.detail))
        s.flush()
        remaining = s.scalars(select(DocumentFlag).where(DocumentFlag.document_id == doc.id)).all()
        blocking = [f for f in remaining if Severity(f.severity) in BLOCKING_SEVERITIES]
        low = [f for f in fields.values() if f.confidence < 0.85 and f.source != FieldSource.USER.value]
        doc.status = (DocStatus.NEEDS_REVIEW if blocking or low else DocStatus.VERIFIED).value
        doc.message = (blocking[0].message if blocking else "Please confirm the highlighted details." if low
                       else "Checked: the details look right.")[:300]

    # ------------------------------------------------------------------ delete / reprocess
    def delete(self, p: Principal, doc_id: uuid.UUID) -> None:
        with self.db.session() as s:
            doc, app = self._doc(s, doc_id, p)
            if not p.is_staff and app.owner_id != p.user_id:
                raise Forbidden("You cannot remove this document.")
            if app.status not in UPLOAD_STATUSES:
                raise Conflict("Documents of a closed application cannot be removed.")
            for sha in [doc.blob_sha256, doc.incoming_sha256, *s.scalars(
                    select(DocumentPage.image_sha256).where(DocumentPage.document_id == doc.id))]:
                release_blob(s, self.blobs, sha)
            doc.blob_sha256 = doc.incoming_sha256 = None
            doc.status, doc.updated_at = DocStatus.DELETED.value, utcnow()
            s.query(Job).filter(Job.document_id == doc.id, Job.status == "QUEUED").delete()
            emit(s, "document.deleted", doc.application_id, {"document_id": str(doc.id), "actor": p.user_id})

    def reprocess(self, p: Principal, doc_id: uuid.UUID) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only staff can re-run checks.")
        with self.db.session() as s:
            doc, _ = self._doc(s, doc_id, p)
            if doc.blob_sha256 is None:
                raise Conflict("The original of this document is not kept (Aadhaar masking), so it cannot be re-read. Ask for a new upload.")
            if doc.status in (DocStatus.QUEUED.value, DocStatus.PROCESSING.value):
                raise Conflict("This document is already being checked.")
            # the stored original becomes the worker's input again (its blob reference moves with it)
            doc.incoming_sha256, doc.blob_sha256 = doc.blob_sha256, None
            doc.status, doc.message, doc.updated_at = DocStatus.QUEUED.value, "Re-checking…", utcnow()
            s.add(Job(kind="process_document", document_id=doc.id, priority=0))
            s.flush()
            return self.present(s, doc, p)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
