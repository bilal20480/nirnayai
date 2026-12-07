"""HTTP layer for credit decisions (Feature 10)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.decision.service import DecisionService

router = APIRouter(prefix="/api/v1", tags=["decision"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> DecisionService:
    return request.app.state.container.decision


Svc = Annotated[DecisionService, Depends(svc)]


class ApproveIn(BaseModel):
    evaluation_id: uuid.UUID
    note: str = Field(max_length=1000)
    referral_notes: dict[str, str] = Field(default_factory=dict, max_length=50)


class DeclineIn(BaseModel):
    evaluation_id: uuid.UUID
    note: str = Field(max_length=1000)


@router.get("/applications/{app_id}/decision", summary="Staff: recommendation, authority, terms, evidence. Borrower: the decision once taken")
def view(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.view(p, app_id)


@router.post("/applications/{app_id}/decision/approve", summary="Sanction within your delegated authority (committee cases need two signatures)")
def approve(app_id: uuid.UUID, body: ApproveIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.approve(p, app_id, body.evaluation_id, body.note, body.referral_notes)


@router.post("/applications/{app_id}/decision/decline", summary="Decline with a recorded reason")
def decline(app_id: uuid.UUID, body: DeclineIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.decline(p, app_id, body.evaluation_id, body.note)
