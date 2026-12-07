"""HTTP layer for KYC (Feature 3)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import Principal, current_principal
from app.core.errors import NotFound, Unprocessable
from app.kyc.service import KycService

router = APIRouter(prefix="/api/v1", tags=["kyc"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]
MAX_FRAME = 3 * 1024 * 1024


def svc(request: Request) -> KycService:
    return request.app.state.container.kyc


Svc = Annotated[KycService, Depends(svc)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CodeIn(_In):
    code: str = Field(min_length=6, max_length=6)


class AadhaarIn(_In):
    aadhaar: str | None = Field(default=None, max_length=14)


class ReviewIn(_In):
    decision: Literal["APPROVE", "REJECT"]
    note: str = Field(min_length=5, max_length=500)


class ScreeningDecisionIn(_In):
    decision: Literal["FALSE_POSITIVE", "CONFIRMED"]
    note: str = Field(min_length=10, max_length=1000)


@router.get("/applications/{app_id}/kyc", summary="KYC status for every applicant")
def overview(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.overview(p, app_id)


@router.get("/applicants/{aid}/kyc", summary="KYC status for one applicant")
def one(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.present_one(p, aid)


@router.post("/applicants/{aid}/kyc/mobile/otp", summary="Send a mobile OTP")
def mobile_otp(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.mobile_send(p, aid)


@router.post("/applicants/{aid}/kyc/mobile/verify", summary="Verify the mobile OTP")
def mobile_verify(aid: uuid.UUID, body: CodeIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.mobile_verify(p, aid, body.code)


@router.post("/applicants/{aid}/kyc/pan", summary="Verify PAN (Protean OPV semantics; cached 30 days)")
def pan(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.verify_pan(p, aid)


@router.post("/applicants/{aid}/kyc/aadhaar/otp", summary="Start Aadhaar e-KYC (OTP to Aadhaar-linked mobile)")
def aadhaar_otp(aid: uuid.UUID, body: AadhaarIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.aadhaar_start(p, aid, body.aadhaar)


@router.post("/applicants/{aid}/kyc/aadhaar/verify", summary="Complete Aadhaar e-KYC")
def aadhaar_verify(aid: uuid.UUID, body: CodeIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.aadhaar_verify(p, aid, body.code)


@router.post("/applicants/{aid}/kyc/digilocker", summary="Pull issued documents from DigiLocker")
def digilocker(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.digilocker(p, aid)


@router.post("/applicants/{aid}/kyc/ckyc/search", summary="CKYC search (masked) and OTP for download")
def ckyc_search(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.ckyc_search(p, aid)


@router.post("/applicants/{aid}/kyc/ckyc/verify", summary="CKYC download after OTP consent")
def ckyc_verify(aid: uuid.UUID, body: CodeIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.ckyc_verify(p, aid, body.code)


@router.post("/applicants/{aid}/kyc/liveness/start", summary="Start a liveness challenge")
def liveness_start(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.liveness_start(p, aid)


@router.post("/applicants/{aid}/kyc/liveness/complete", summary="Submit the challenge photos (multipart: nonce + frames)")
async def liveness_complete(aid: uuid.UUID, p: PrincipalDep, s: Svc, nonce: Annotated[str, Form(max_length=64)],
                            frames: Annotated[list[UploadFile], File()]) -> dict[str, Any]:
    if not 2 <= len(frames) <= 5:
        raise Unprocessable("Send the photos for every step of the check.")
    data = []
    for f in frames:
        b = await f.read(MAX_FRAME + 1)
        if len(b) > MAX_FRAME:
            raise Unprocessable("Each photo must be under 3 MB.")
        data.append(b)
    return await run_in_threadpool(s.liveness_complete, p, aid, nonce, data)


@router.post("/applicants/{aid}/kyc/screen", summary="Run sanctions screening now")
def screen(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.screen(p, aid)


@router.post("/applicants/{aid}/kyc/screening-decision", summary="Compliance: false positive or confirmed match")
def screening_decision(aid: uuid.UUID, body: ScreeningDecisionIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.screening_decision(p, aid, body.decision, body.note)


@router.post("/applicants/{aid}/kyc/review", summary="Underwriter: approve or reject a KYC under review")
def review(aid: uuid.UUID, body: ReviewIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.review(p, aid, body.decision, body.note)


@router.post("/admin/watchlists/{list_name}/import", summary="Import UNSC XML (format=un_xml) or MHA/internal CSV")
async def import_list(list_name: Literal["UNSC", "MHA", "SAMPLE"], request: Request, p: PrincipalDep, s: Svc,
                      format: Literal["un_xml", "csv"] = "un_xml") -> dict[str, Any]:
    data = await request.body()
    if len(data) > 50 * 1024 * 1024:
        raise Unprocessable("List file too large.")
    return await run_in_threadpool(s.import_watchlist, p, list_name, data, format)


@router.get("/dev/otp/{purpose}/{aid}", tags=["dev"], summary="DEV ONLY: last OTP sent (replaces the SMS gateway)")
def dev_otp(purpose: Literal["mobile", "aadhaar", "ckyc"], aid: uuid.UUID, s: Svc) -> dict[str, Any]:
    code = s.dev_otp(purpose, aid)
    if code is None:
        raise NotFound("No code sent yet.")
    return {"code": code, "note": "Development only. Real codes go by SMS."}
