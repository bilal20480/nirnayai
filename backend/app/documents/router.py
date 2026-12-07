"""HTTP layer for documents.

Uploads are the raw file as the request body (not multipart): the server streams it to a
temp file in 64 KB chunks, hashing in the same pass and cutting the connection off as soon as
the size limit is passed — O(b) time, O(1) memory. Metadata travels in the query string;
the PDF password in a header (never logged, never stored).
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from app.core.auth import Principal, current_principal
from app.core.errors import ApiError, Unprocessable
from app.documents.service import DocumentService, UploadError
from app.intake.service import parse_if_match

router = APIRouter(prefix="/api/v1", tags=["documents"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]
CHUNK = 64 * 1024


class TooLarge(ApiError):
    status, code, title = 413, "too_large", "File too large"


def svc(request: Request) -> DocumentService:
    return request.app.state.container.documents


Svc = Annotated[DocumentService, Depends(svc)]


@router.post("/applications/{app_id}/documents", status_code=201, summary="Upload a document (raw file body)")
async def upload(
    app_id: uuid.UUID, request: Request, p: PrincipalDep, s: Svc,
    checklist_code: Annotated[str, Query(min_length=2, max_length=40, pattern=r"^[A-Z0-9_]+$")],
    applicant_id: uuid.UUID | None = None,
    filename: Annotated[str, Query(max_length=200)] = "upload",
    x_pdf_password: Annotated[str | None, Header(alias="X-Pdf-Password", max_length=64)] = None,
) -> JSONResponse:
    limit = request.app.state.settings.max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise TooLarge(f"Files can be up to {limit // (1024 * 1024)} MB.")
    digest = hashlib.sha256()
    size = 0
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as tmp:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:  # stop reading the moment the limit is passed
                raise TooLarge(f"Files can be up to {limit // (1024 * 1024)} MB.")
            digest.update(chunk)
            tmp.write(chunk)
        if size == 0:
            raise UploadError("The file is empty.", errors=[{"field": "file", "message": "The file is empty."}])
        tmp.seek(0)
        data = tmp.read()
    name = Path(unquote(filename)).name or "upload"
    body, created = await run_in_threadpool(
        s.upload, p, app_id, checklist_code=checklist_code, applicant_id=applicant_id, filename=name,
        data=data, upload_sha=digest.hexdigest(), password=x_pdf_password or None,
    )
    return JSONResponse(body, status_code=201 if created else 200,
                        headers={"Location": f"/api/v1/documents/{body['id']}", "ETag": f'"v{body["version"]}"'})


@router.get("/applications/{app_id}/documents", summary="Checklist progress with documents (supports If-None-Match)")
def progress(app_id: uuid.UUID, request: Request, p: PrincipalDep, s: Svc) -> Response:
    body = s.progress(p, app_id)  # authorises first
    etag = s.progress_etag(app_id)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(body, headers={"ETag": etag, "Cache-Control": "private, no-cache"})


@router.get("/documents/{doc_id}", summary="Document detail: fields, flags, pages")
def get_document(doc_id: uuid.UUID, p: PrincipalDep, s: Svc) -> JSONResponse:
    body = s.get(p, doc_id)
    return JSONResponse(body, headers={"ETag": f'"v{body["version"]}"', "Cache-Control": "private, no-store"})


@router.get("/documents/{doc_id}/pages/{page_no}/image", summary="Stored page image (masked where required)")
def page_image(doc_id: uuid.UUID, page_no: int, p: PrincipalDep, s: Svc) -> Response:
    data, media = s.page_image(p, doc_id, page_no)
    return Response(data, media_type=media, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.patch("/documents/{doc_id}/fields", summary="Confirm or correct extracted fields")
def correct(doc_id: uuid.UUID, p: PrincipalDep, s: Svc, values: Annotated[dict[str, Any], Body()],
            if_match: Annotated[str | None, Header(alias="If-Match")] = None) -> JSONResponse:
    if not values or len(values) > 30:
        raise Unprocessable("Send between 1 and 30 fields.")
    body = s.correct_fields(p, doc_id, parse_if_match(if_match), {k: str(v) for k, v in values.items()})
    return JSONResponse(body, headers={"ETag": f'"v{body["version"]}"'})


@router.delete("/documents/{doc_id}", status_code=204, summary="Remove an uploaded document")
def delete(doc_id: uuid.UUID, p: PrincipalDep, s: Svc) -> Response:
    s.delete(p, doc_id)
    return Response(status_code=204)


@router.post("/documents/{doc_id}/reprocess", summary="Staff: re-run the checks")
def reprocess(doc_id: uuid.UUID, p: PrincipalDep, s: Svc) -> JSONResponse:
    return JSONResponse(s.reprocess(p, doc_id), status_code=202)
