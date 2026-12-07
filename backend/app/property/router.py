"""HTTP layer for property valuation (Feature 6)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import Principal, current_principal
from app.property.service import PropertyService

router = APIRouter(prefix="/api/v1", tags=["property"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> PropertyService:
    return request.app.state.container.property


Svc = Annotated[PropertyService, Depends(svc)]


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    area_sqft: int | None = Field(default=None, ge=50, le=1_000_000, description="Built-up area from the site visit, if not in the application")
    floor: int | None = Field(default=None, ge=0, le=200)


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Decimal = Field(gt=0, le=Decimal("10000000000"), description="Fair market value in rupees")
    area_sqft: int = Field(ge=50, le=1_000_000, description="Area measured at the site")
    construction_stage_pct: int | None = Field(default=None, ge=0, le=100)
    remarks: str = Field(default="", max_length=1000)


@router.post("/applications/{app_id}/property/valuation", summary="Staff: run AVM and checks, assign valuers")
def run(app_id: uuid.UUID, p: PrincipalDep, s: Svc, body: RunIn | None = None) -> dict[str, Any]:
    body = body or RunIn()
    s.run(p, app_id, body.area_sqft, body.floor)
    return s.get(p, app_id)


@router.get("/applications/{app_id}/property", summary="Valuation status (borrower) or full valuation file (staff)")
def get(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/valuer/assignments", summary="Valuer: own assignments")
def assignments(p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.assignments(p)


@router.post("/valuations/{valuation_id}/report", summary="Valuer: submit a valuation report")
def report(valuation_id: uuid.UUID, body: ReportIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.report(p, valuation_id, int(body.value * 100), body.area_sqft, body.construction_stage_pct, body.remarks)
