"""HTTP layer for data connectors (Feature 4)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field

from app.connectors.service import ConnectorService
from app.core.auth import Principal, current_principal
from app.core.errors import NotFound

router = APIRouter(prefix="/api/v1", tags=["data"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> ConnectorService:
    return request.app.state.container.connectors


Svc = Annotated[ConnectorService, Depends(svc)]


class AaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: int = Field(default=12, ge=3, le=24)


class CodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=6)


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool


@router.get("/applications/{app_id}/data", summary="All fetched data for the case")
def overview(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.overview(p, app_id)


@router.post("/applicants/{aid}/aa/consents", status_code=201, summary="Create an Account Aggregator consent request")
def aa_create(aid: uuid.UUID, body: AaIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.aa_create(p, aid, body.months)


@router.post("/aa/notifications", summary="AA → FIU notification (HMAC-signed)")
async def aa_notification(request: Request, s: Svc, x_signature: Annotated[str | None, Header(alias="X-Signature")] = None) -> dict[str, Any]:
    return s.notification(await request.body(), x_signature)


@router.post("/applicants/{aid}/bureau/pull", summary="Credit bureau pull (reuses a report < 30 days old)")
def bureau_pull(aid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.bureau_pull(p, aid)


@router.post("/applicants/{aid}/{kind}/otp", summary="Start GST / income-tax consent (OTP)")
def otp_start(aid: uuid.UUID, kind: Literal["gst", "tax"], p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.otp_start(p, aid, kind)


@router.post("/applicants/{aid}/{kind}/verify", summary="Complete GST / income-tax consent and fetch")
def otp_verify(aid: uuid.UUID, kind: Literal["gst", "tax"], body: CodeIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.otp_verify(p, aid, kind, body.code)


@router.post("/data-consents/{cid}/revoke", summary="Revoke a data consent and delete the data")
def revoke(cid: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.revoke(p, cid)


# ---------------------------------------------------------------- simulated AA app (dev only)
@router.get("/sim/aa/{handle}", tags=["dev"], summary="DEV: simulated AA consent screen data")
def sim_view(handle: str, request: Request, s: Svc) -> dict[str, Any]:
    if request.app.state.settings.env == "prod":
        raise NotFound("Not available.")
    return s.sim_aa_view(handle)


@router.post("/sim/aa/{handle}/decision", tags=["dev"], summary="DEV: customer approves / rejects in the simulated AA app")
def sim_decide(handle: str, body: DecideIn, request: Request, s: Svc) -> dict[str, Any]:
    if request.app.state.settings.env == "prod":
        raise NotFound("Not available.")
    return s.sim_aa_decide(handle, body.approve)


@router.get("/dev/otp-data/{kind}/{aid}", tags=["dev"], summary="DEV: last GST / tax OTP")
def dev_code(kind: Literal["gst", "tax"], aid: uuid.UUID, request: Request, s: Svc) -> dict[str, Any]:
    if request.app.state.settings.env == "prod":
        raise NotFound("Not available.")
    code = s.otp.dev_last_code(kind, str(aid))
    if not code:
        raise NotFound("No code sent yet.")
    return {"code": code}
