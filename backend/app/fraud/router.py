"""HTTP layer for the fraud graph (Feature 8). Staff only."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.fraud.service import FraudService

router = APIRouter(prefix="/api/v1", tags=["fraud"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> FraudService:
    return request.app.state.container.fraud


Svc = Annotated[FraudService, Depends(svc)]


class ReviewIn(BaseModel):
    decision: Literal["CLEARED", "CONFIRMED"]
    note: str = Field(min_length=10, max_length=1000)


@router.get("/applications/{app_id}/fraud", summary="Fraud signals, linked applications and score (staff)")
def get(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/applications/{app_id}/fraud/history", summary="Fraud assessment snapshots (staff)")
def history(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.history(p, app_id)


@router.post("/applications/{app_id}/fraud/review", summary="Fraud control unit decision: CLEARED or CONFIRMED")
def review(app_id: uuid.UUID, body: ReviewIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.review(p, app_id, body.decision, body.note)


@router.get("/fraud/alerts", summary="Latest MEDIUM / HIGH fraud assessments, highest score first (staff)")
def alerts(p: PrincipalDep, s: Svc, band: Annotated[list[Literal["HIGH", "MEDIUM", "LOW"]] | None, Query()] = None) -> list[dict[str, Any]]:
    return s.alerts(p, tuple(band or ("HIGH", "MEDIUM")))
