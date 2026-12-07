"""HTTP layer for sanction letters, KFS and e-signature (Feature 14) and for reports."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.core.errors import NotFound
from app.reports.service import ReportService, to_csv
from app.sanction.service import SanctionService

router = APIRouter(prefix="/api/v1", tags=["sanction"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> SanctionService:
    return request.app.state.container.sanction


def reports(request: Request) -> ReportService:
    return request.app.state.container.reports


Svc = Annotated[SanctionService, Depends(svc)]
Reports = Annotated[ReportService, Depends(reports)]


class SignIn(BaseModel):
    code: str = Field(max_length=6)
    consent: bool


class ExitIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


@router.get("/applications/{app_id}/sanction", summary="Sanction letter and Key Facts Statement (JSON)")
def view(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.view(p, app_id)


@router.get("/applications/{app_id}/sanction/pdf", summary="Sanction letter and KFS as PDF (the bytes the signature covers)")
def pdf(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> Response:
    data, name = s.pdf(p, app_id)
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


@router.post("/applications/{app_id}/sanction/code", summary="Borrower: send the signing code to the registered mobile")
def send_code(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.send_code(p, app_id)


@router.post("/applications/{app_id}/sanction/sign", summary="Borrower: sign with the code")
def sign(app_id: uuid.UUID, body: SignIn, request: Request, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.sign(p, app_id, body.code, body.consent, ip=request.client.host if request.client else None, user_agent=request.headers.get("user-agent"))


@router.post("/applications/{app_id}/sanction/exit", summary="Borrower: exit within the cooling-off period")
def exit_(app_id: uuid.UUID, body: ExitIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.exit(p, app_id, body.reason)


@router.get("/applications/{app_id}/sanction/verify", summary="Integrity: PDF hash, accepted terms, signature")
def verify(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.verify(p, app_id)


@router.get("/dev/sanction-otp/{app_id}", tags=["dev"], summary="DEV ONLY: last signing code sent")
def dev_code(app_id: uuid.UUID, s: Svc) -> dict[str, Any]:
    code = s.dev_code(app_id)
    if code is None:
        raise NotFound("No code sent yet.")
    return {"code": code, "note": "Development only. Real codes go by SMS."}


@router.get("/reports/{name}", summary="Staff: sanction-register | decision-mis | fraud-register (format=json|csv)")
def report(name: str, p: PrincipalDep, r: Reports, date_from: Annotated[date, Query()], date_to: Annotated[date, Query()],
           format: Literal["json", "csv"] = "json") -> Any:
    out = r.run(p, name, date_from, date_to)
    if format == "csv":
        return Response(to_csv(out["rows"]), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}-{date_from}-{date_to}.csv"'})
    return out
