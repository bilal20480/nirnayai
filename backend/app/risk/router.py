"""HTTP layer for the credit risk model (Feature 7). Staff only."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from app.core.auth import Principal, current_principal
from app.risk.service import RiskService

router = APIRouter(prefix="/api/v1", tags=["risk"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> RiskService:
    return request.app.state.container.risk


Svc = Annotated[RiskService, Depends(svc)]


@router.get("/applications/{app_id}/risk", summary="PD, LGD, expected loss and reason codes (recomputed only if inputs changed)")
def get(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/applications/{app_id}/risk/history", summary="Risk snapshots for an application")
def history(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.history(p, app_id)


@router.get("/risk/model", summary="Model card: bins, WoE, points, validation metrics")
def model_card(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.model_card(p)
