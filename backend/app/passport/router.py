"""HTTP layer for decision passports (Feature 12)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request

from app.core.auth import Principal, current_principal
from app.passport.service import PassportService

router = APIRouter(prefix="/api/v1", tags=["passport"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> PassportService:
    return request.app.state.container.passport


Svc = Annotated[PassportService, Depends(svc)]


@router.get("/passport/public-key", summary="The lender's passport signing key (no login needed)")
def public_key(s: Svc) -> dict[str, str]:
    return s.public_key()


@router.post("/passport/verify", summary="Verify an exported passport document (no login needed)")
def verify(s: Svc, doc: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    return s.verify_document(doc, s.public_key()["public_key"])


@router.get("/applications/{app_id}/passport", summary="Staff: the full passport. Borrower: the public sections with Merkle proofs")
def get(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/applications/{app_id}/passport/verify", summary="Staff: integrity, ledger link and engine replay")
def verify_stored(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.verify_stored(p, app_id)


@router.get("/passport/ledger", summary="Staff: ledger head; ?verify=true walks the whole chain")
def ledger(p: PrincipalDep, s: Svc, verify: bool = False) -> dict[str, Any]:
    return s.ledger(p, verify)
