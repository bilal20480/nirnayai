"""HTTP layer for eligibility (Feature 5)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from app.core.auth import Principal, current_principal
from app.core.errors import Forbidden
from app.eligibility.service import EligibilityService

router = APIRouter(prefix="/api/v1", tags=["eligibility"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> EligibilityService:
    return request.app.state.container.eligibility


Svc = Annotated[EligibilityService, Depends(svc)]


@router.get("/applications/{app_id}/eligibility", summary="Assessed eligibility (recomputed only if inputs changed)")
def get(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/applications/{app_id}/eligibility/what-if", summary="Instant what-if (nothing stored)")
def what_if(app_id: uuid.UUID, p: PrincipalDep, s: Svc, tenure_months: Annotated[int | None, Query()] = None,
            amount: Annotated[Decimal | None, Query(ge=0, le=Decimal("1000000000"))] = None) -> dict[str, Any]:
    return s.what_if(p, app_id, tenure_months, int(amount * 100) if amount is not None else None)


@router.get("/applications/{app_id}/eligibility/history", summary="Staff: assessment snapshots")
def history(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    if not p.is_staff:
        raise Forbidden("Only staff can view assessment history.")
    return s.history(p, app_id)
