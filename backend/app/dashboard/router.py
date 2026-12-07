"""HTTP layer for the management dashboard (Feature 16)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from app.core.auth import Principal, current_principal
from app.dashboard.service import DashboardService

router = APIRouter(prefix="/api/v1", tags=["dashboard"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> DashboardService:
    return request.app.state.container.dashboard


@router.get("/dashboard", summary="KPIs vs the previous period, funnel, TAT, daily series, product mix, live book and operations")
def overview(p: PrincipalDep, s: Annotated[DashboardService, Depends(svc)], days: Annotated[int, Query()] = 30) -> dict[str, Any]:
    return s.overview(p, days)
