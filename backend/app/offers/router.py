"""HTTP layer for counter-offers and offer options (Feature 13)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.offers.service import OfferService

router = APIRouter(prefix="/api/v1", tags=["offers"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> OfferService:
    return request.app.state.container.offers


Svc = Annotated[OfferService, Depends(svc)]


class AcceptIn(BaseModel):
    option_id: str = Field(max_length=64)
    declaration_accepted: bool


class DeclineIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


class ReviewIn(BaseModel):
    path: str = Field(max_length=32)
    note: str | None = Field(default=None, max_length=500)


class OptionIn(BaseModel):
    amount: Decimal = Field(gt=0, le=Decimal("1000000000"), description="rupees")
    tenure_months: int = Field(ge=12, le=480)


@router.get("/applications/{app_id}/offer", summary="Offer options after approval (APR, EMI, totals) and ways to reach the requested amount")
def view(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.view(p, app_id)


@router.post("/applications/{app_id}/offer/accept", summary="Borrower: accept one option with the declaration")
def accept(app_id: uuid.UUID, body: AcceptIn, request: Request, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.accept(p, app_id, body.option_id, body.declaration_accepted, ip=request.client.host if request.client else None,
                    user_agent=request.headers.get("user-agent"))


@router.post("/applications/{app_id}/offer/decline", summary="Borrower: decline the offer (withdraws the application)")
def decline(app_id: uuid.UUID, body: DeclineIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.decline(p, app_id, body.reason)


@router.post("/applications/{app_id}/offer/review", summary="Borrower: ask to be reconsidered for the full amount via one path")
def review(app_id: uuid.UUID, body: ReviewIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.request_review(p, app_id, body.path, body.note)


@router.post("/applications/{app_id}/offer/options", summary="Staff: add a custom option within the sanction")
def add_option(app_id: uuid.UUID, body: OptionIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.add_option(p, app_id, int(body.amount * 100), body.tenure_months)
