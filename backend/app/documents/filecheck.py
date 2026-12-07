"""Upload safety checks (OWASP File Upload Cheat Sheet) and PDF inspection.

Everything here runs synchronously in the API request because it is cheap (milliseconds)
and the borrower must get an immediate answer ("wrong password", "not a PDF or photo").
Heavy work (OCR, extraction) happens later in the worker.
"""

from __future__ import annotations

import io
import logging
import re
import warnings
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageOps

log = logging.getLogger("nirnay.documents")

PDF, JPEG, PNG = "application/pdf", "image/jpeg", "image/png"


class UploadRejected(ValueError):
    """A problem the uploader can fix (shown to them as-is)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PasswordRequired(UploadRejected):
    pass


def sniff(head: bytes) -> str:
    """Type from magic bytes; the extension and Content-Type header are never trusted."""
    if head.startswith(b"%PDF-"):
        return PDF
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    raise UploadRejected("unsupported_type", "Upload a PDF, JPG or PNG file.")


# ---------------------------------------------------------------- images
def sanitize_image(data: bytes, media_type: str, max_megapixels: int) -> tuple[bytes, str, int, int]:
    """Strict decode + re-encode. Drops anything appended to the image and all metadata
    (EXIF GPS location, device). Applies EXIF rotation first so phone photos stand upright."""
    limit = max_megapixels * 1_000_000
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        old = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = limit
        try:
            with Image.open(io.BytesIO(data)) as probe:
                probe.verify()
            img = Image.open(io.BytesIO(data))
            img.load()
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise UploadRejected("image_too_large", f"The image is larger than {max_megapixels} megapixels.") from exc
        except Exception as exc:
            raise UploadRejected("corrupt_image", "This image file is damaged or not a real image.") from exc
        finally:
            Image.MAX_IMAGE_PIXELS = old
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    out = io.BytesIO()
    if media_type == JPEG:
        img.save(out, "JPEG", quality=90, optimize=True)
    else:
        img.save(out, "PNG", optimize=True)
        media_type = PNG
    return out.getvalue(), media_type, img.width, img.height


# ---------------------------------------------------------------- PDFs
_DANGEROUS = (b"/JavaScript", b"/Launch", b"/EmbeddedFile", b"/RichMedia")
_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?")


def parse_pdf_date(value: str | None) -> str | None:
    if not value:
        return None
    m = _PDF_DATE.match(value.strip())
    if not m:
        return None
    parts = [int(p) if p else d for p, d in zip(m.groups(), (0, 1, 1, 0, 0, 0))]
    try:
        return datetime(*parts, tzinfo=UTC).isoformat()  # type: ignore[arg-type]
    except ValueError:
        return None


@dataclass
class PdfInfo:
    pages: int
    encrypted: bool
    producer: str | None = None
    creator: str | None = None
    created: str | None = None
    modified: str | None = None
    eof_markers: int = 1
    signatures: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def inspect_pdf(data: bytes, password: str | None, max_pages: int) -> tuple[PdfInfo, bytes]:
    """Validate a PDF and collect authenticity metadata.

    Returns (info, bytes to keep). Password-protected statements are re-saved *without*
    encryption so the worker never needs the password (the password itself is not stored).
    """
    try:
        pdf = pdfium.PdfDocument(data, password=password or None)
    except pdfium.PdfiumError as exc:
        msg = str(exc).lower()
        if "password" in msg:
            if password:
                raise PasswordRequired("wrong_password", "That password did not open the PDF. Please check and try again.") from exc
            raise PasswordRequired(
                "password_required",
                "This PDF is password-protected. Enter its password (bank statements often use part of your name and date of birth).",
            ) from exc
        raise UploadRejected("corrupt_pdf", "This PDF is damaged and cannot be opened.") from exc
    try:
        pages = len(pdf)
        if pages == 0:
            raise UploadRejected("empty_pdf", "This PDF has no pages.")
        if pages > max_pages:
            raise UploadRejected("too_many_pages", f"This PDF has {pages} pages; the limit is {max_pages}. Split it and upload in parts.")
        js = pdfium_c.FPDFDoc_GetJavaScriptActionCount(pdf.raw)
        attachments = pdf.count_attachments()
        if js > 0 or attachments > 0 or any(tok in data for tok in _DANGEROUS):
            raise UploadRejected("active_content", "This PDF contains scripts or embedded files, which we do not accept. "
                                 "Download a fresh copy from the source and try again.")
        encrypted = pdfium_c.FPDF_GetSecurityHandlerRevision(pdf.raw) != -1
        meta = pdf.get_metadata_dict(skip_empty=True)
        info = PdfInfo(
            pages=pages, encrypted=encrypted,
            producer=(meta.get("Producer") or None), creator=(meta.get("Creator") or None),
            created=parse_pdf_date(meta.get("CreationDate")), modified=parse_pdf_date(meta.get("ModDate")),
            eof_markers=max(1, data.count(b"%%EOF")),
        )
        info.signatures = check_signatures(data, password)
        if encrypted:
            buf = io.BytesIO()
            pdf.save(buf, flags=pdfium_c.FPDF_REMOVE_SECURITY)
            data = buf.getvalue()
        return info, data
    finally:
        pdf.close()


def check_signatures(data: bytes, password: str | None) -> list[dict[str, Any]]:
    """Validate embedded digital signatures with pyHanko (offline; no network fetching).

    ``intact`` = the signed bytes were not changed; ``covers_whole_file`` = nothing was
    appended after signing; ``trusted`` needs a trust root and is reported separately.
    """
    if b"/ByteRange" not in data:
        return []
    try:
        with warnings.catch_warnings():  # pyhanko imports legacy DSA support; not relevant here
            warnings.simplefilter("ignore")
            from pyhanko.pdf_utils.reader import PdfFileReader
            from pyhanko.sign.validation import validate_pdf_signature
            from pyhanko_certvalidator import ValidationContext
    except ImportError:  # pragma: no cover
        return [{"checked": False, "reason": "pyhanko not installed"}]
    # an untrusted (e.g. self-signed) signer is normal here; trust is reported, not logged as an error
    for name in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    out: list[dict[str, Any]] = []
    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
        if reader.encrypted and password:
            reader.decrypt(password)
        for sig in reader.embedded_signatures:
            try:
                status = validate_pdf_signature(sig, ValidationContext(allow_fetching=False))
                cert = status.signing_cert
                out.append({
                    "checked": True, "intact": bool(status.intact), "valid": bool(status.valid),
                    "trusted": bool(status.trusted), "coverage": str(status.coverage.name) if status.coverage else None,
                    "covers_whole_file": bool(status.coverage and status.coverage.name == "ENTIRE_FILE"),
                    "signer": cert.subject.human_friendly if cert is not None else None,
                    "signed_at": status.signer_reported_dt.isoformat() if status.signer_reported_dt else None,
                })
            except Exception as exc:  # malformed signature dictionary
                out.append({"checked": True, "intact": False, "valid": False, "trusted": False, "error": type(exc).__name__})
    except Exception as exc:
        log.warning("signature check failed: %s", type(exc).__name__)
        out.append({"checked": False, "reason": type(exc).__name__})
    return out
