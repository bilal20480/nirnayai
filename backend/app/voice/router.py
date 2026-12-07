"""HTTP layer for the voice assistant (docs/18). Uploads are the raw body, read with a hard size cap."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.documents.enums import DocType
from app.documents.router import TooLarge
from app.documents.service import UploadError
from app.intake.service import parse_if_match
from app.voice.service import VoiceService

router = APIRouter(prefix="/api/v1", tags=["voice"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> VoiceService:
    return request.app.state.container.voice


Svc = Annotated[VoiceService, Depends(svc)]


class AadhaarIn(BaseModel):
    applicant_id: uuid.UUID
    token: str = Field(min_length=20, max_length=1000)


@router.get("/applications/{app_id}/completeness", summary="What is still needed before submit (same checks as submit)")
def completeness(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.completeness(p, app_id)


@router.post("/applications/{app_id}/prefill/document",
             summary="Read a document in memory and suggest form values (nothing is stored)")
async def prefill_document(
    app_id: uuid.UUID, request: Request, p: PrincipalDep, s: Svc,
    applicant_id: uuid.UUID | None = None, expect: DocType | None = None,
    x_pdf_password: Annotated[str | None, Header(alias="X-Pdf-Password", max_length=64)] = None,
) -> dict[str, Any]:
    limit = request.app.state.settings.max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise TooLarge(f"Files can be up to {limit // (1024 * 1024)} MB.")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise TooLarge(f"Files can be up to {limit // (1024 * 1024)} MB.")
    if not buf:
        raise UploadError("The file is empty.", errors=[{"field": "file", "message": "The file is empty."}])
    return await run_in_threadpool(s.prefill, p, app_id, bytes(buf), applicant_id=applicant_id, expect=expect,
                                   password=x_pdf_password or None)


@router.post("/applications/{app_id}/prefill/aadhaar", summary="Save the Aadhaar read from a card (token, never the number)")
def prefill_aadhaar(app_id: uuid.UUID, data: AadhaarIn, p: PrincipalDep, s: Svc,
                    if_match: Annotated[str | None, Header(alias="If-Match")] = None) -> JSONResponse:
    body = s.apply_aadhaar(p, app_id, data.applicant_id, data.token, parse_if_match(if_match))
    return JSONResponse(body, headers={"ETag": f'"v{body["version"]}"'})
