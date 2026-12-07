"""Voice-assisted application support (docs/18).

* `completeness` — the exact list `submit` would reject with, so the assistant asks only for
  what is still missing (one indexed read + O(applicants · fields)).
* `prefill` — reads one document **in memory** with the Feature 2 functions (sniff → sanitise →
  quality → OCR → classify → extract) and returns form suggestions. Nothing is stored. The
  Aadhaar number never leaves the server: the response carries the last 4 digits and a short
  AES-GCM token bound to the user, application and applicant.
* `apply_aadhaar` — redeems that token through the normal personal-section path (vault).
"""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import timedelta
from typing import Any

from PIL import Image

from app.core.auth import Principal
from app.core.config import Settings
from app.core.crypto import Cipher
from app.core.errors import Forbidden, Unprocessable
from app.core.time import utcnow
from app.documents.classify import classify
from app.documents.enums import DocType
from app.documents.extract import extract, find_aadhaar
from app.documents.filecheck import PDF, UploadRejected, inspect_pdf, sanitize_image, sniff
from app.documents.ocr import OcrEngine, printable_chars, read_image, read_pdf
from app.documents.pipeline import TYPE_LABEL
from app.documents.quality import assess
from app.documents.service import UploadError
from app.intake.service import IntakeService
from app.kyc.otp import RateLimiter
from app.voice.prefill import LOW_CONFIDENCE, suggestions

TOKEN_TTL = timedelta(minutes=15)
PREFILL_PER_HOUR = 30
PREFILL_TYPES = frozenset({DocType.PAN_CARD, DocType.AADHAAR, DocType.PASSPORT, DocType.VOTER_ID, DocType.DRIVING_LICENCE,
                           DocType.SALARY_SLIP, DocType.FORM_16, DocType.ITR, DocType.PROPERTY_DOC})


class VoiceService:
    def __init__(self, intake: IntakeService, ocr: OcrEngine, settings: Settings, limiter: RateLimiter) -> None:
        self.intake = intake
        self.ocr = ocr
        self.settings = settings
        self.limiter = limiter
        # a separate associated-data label: a prefill token can never be confused with a stored ciphertext
        self.tokens = Cipher(settings.data_key_bytes, associated_data=b"nirnay:voice-aadhaar:v1")

    # ------------------------------------------------------------------ completeness
    def completeness(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        i = self.intake
        with i.db.session() as s:
            app = i._load(s, app_id, p)
            missing = i.completeness_errors(app, i._latest_consents(s, app)) if app.status == "DRAFT" else []
            return {
                "id": str(app.id), "case_no": app.case_no, "status": app.status, "version": app.version,
                "product": app.product, "purpose": app.purpose, "editable": app.status == "DRAFT",
                "complete": app.status == "DRAFT" and not missing, "missing": missing,
                "applicants": [{"id": str(a.id), "index": n, "role": a.role, "name": a.full_name}
                               for n, a in enumerate(app.applicants)],
            }

    # ------------------------------------------------------------------ prefill
    def _owned_draft(self, p: Principal, app_id: uuid.UUID, applicant_id: uuid.UUID | None) -> uuid.UUID:
        i = self.intake
        with i.db.session() as s:
            app = i._load(s, app_id, p, for_write=True)
            i._require_editable(app)
            if applicant_id is None:
                return app.applicants[0].id
            return i._find_applicant(app, applicant_id).id

    def prefill(self, p: Principal, app_id: uuid.UUID, data: bytes, *, applicant_id: uuid.UUID | None = None,
                expect: DocType | None = None, password: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        applicant = self._owned_draft(p, app_id, applicant_id)
        self.limiter.hit(f"voice-prefill:{p.user_id}", PREFILL_PER_HOUR, timedelta(hours=1))
        try:
            media = sniff(data[:16])
            if media == PDF:
                _, data = inspect_pdf(data, password, self.settings.max_pdf_pages)
                pages, _ = read_pdf(data, self.ocr, self.settings.ocr_max_side_px)
            else:
                data, media, _, _ = sanitize_image(data, media, self.settings.max_image_megapixels)
                img = Image.open(io.BytesIO(data)).convert("RGB")
                q = assess(img)
                if not q.ok:
                    raise Unprocessable(q.message or "Please retake the photo.", errors=[{"field": "file", "message": q.message or "Low quality"}],
                                        extra={"reason": "low_quality"})
                pages = [read_image(img, self.ocr)]
        except UploadRejected as exc:
            field = "password" if exc.code in ("password_required", "wrong_password") else "file"
            raise UploadError(str(exc), errors=[{"field": field, "message": str(exc)}], extra={"reason": exc.code}) from exc
        chars = sum(printable_chars(pg.boxes) for pg in pages)
        if chars < 15:
            raise Unprocessable("We could not read any text. Retake the photo in good light with the whole document "
                                "in the frame, or upload the PDF.", errors=[{"field": "file", "message": "No text found"}],
                                extra={"reason": "no_text"})
        text = "\n".join(pg.text for pg in pages)
        detected = classify(text, printable_chars=chars).doc_type
        use = expect if (detected == DocType.OTHER and expect is not None) else detected
        ex = extract(use, pages) if use in PREFILL_TYPES else None
        sugg = [x.as_dict() for x in suggestions(use, ex)] if ex else []
        aadhaar = None
        if use == DocType.AADHAAR and ex is not None:
            number = ex.secrets.get("aadhaar") or find_aadhaar(text)
            if number:
                aadhaar = {"masked": f"XXXX XXXX {number[-4:]}", "last4": number[-4:],
                           "token": self._token(p, app_id, applicant, number)}
            ex.secrets.clear()
        return {
            "doc_type": use.value, "detected": detected.value, "label": TYPE_LABEL[use].removeprefix("a ").removeprefix("an "),
            "expected": expect.value if expect else None, "matches_expected": expect is None or use == expect,
            "applicant_id": str(applicant), "suggestions": sugg, "aadhaar": aadhaar,
            "unread": ex.missing() if ex else [], "review_below": LOW_CONFIDENCE,
            "ms": round((time.perf_counter() - t0) * 1000),
        }

    # ------------------------------------------------------------------ Aadhaar token
    def _token(self, p: Principal, app_id: uuid.UUID, applicant_id: uuid.UUID, number: str) -> str:
        exp = int((utcnow() + TOKEN_TTL).timestamp())
        return self.tokens.encrypt(json.dumps({"n": number, "u": p.user_id, "a": str(app_id), "p": str(applicant_id), "e": exp},
                                              separators=(",", ":")))

    def apply_aadhaar(self, p: Principal, app_id: uuid.UUID, applicant_id: uuid.UUID, token: str, expected: int) -> dict[str, Any]:
        try:
            claims = json.loads(self.tokens.decrypt(token))
        except Exception as exc:  # tampered, truncated or from another key
            raise Unprocessable("This Aadhaar reading is not valid. Please upload the card again.",
                                errors=[{"field": "token", "message": "Invalid token"}]) from exc
        if claims["u"] != p.user_id or claims["a"] != str(app_id) or claims["p"] != str(applicant_id):
            raise Forbidden("This Aadhaar reading belongs to a different application.")
        if claims["e"] < int(utcnow().timestamp()):
            raise Unprocessable("This Aadhaar reading has expired. Please upload the card again.",
                                errors=[{"field": "token", "message": "Expired"}])
        return self.intake.patch_applicant(p, app_id, applicant_id, "personal", expected, {"aadhaar": claims["n"]})
