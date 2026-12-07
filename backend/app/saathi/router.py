"""HTTP layer for Saathi, the loan companion (Feature 17)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.saathi.service import SaathiService

router = APIRouter(prefix="/api/v1", tags=["saathi"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> SaathiService:
    return request.app.state.container.saathi


Svc = Annotated[SaathiService, Depends(svc)]


class AskIn(BaseModel):
    text: str = Field(max_length=500)
    application_id: uuid.UUID | None = None
    lang: Literal["en", "hi"] | None = None


class ReadIn(BaseModel):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=100)


@router.post("/saathi/ask", summary="Ask Saathi (answers from your own application's live data; English or Hindi)")
def ask(body: AskIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.ask(p, body.text, body.application_id, body.lang)


@router.get("/saathi/history", summary="Your recent conversation with Saathi")
def history(p: PrincipalDep, s: Svc, application_id: Annotated[uuid.UUID | None, Query()] = None) -> list[dict[str, Any]]:
    return s.history(p, application_id)


@router.get("/saathi/notifications", summary="Your notifications and unread count")
def notifications(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.notifications(p)


@router.post("/saathi/notifications/read", summary="Mark notifications read (all when no ids)")
def read(body: ReadIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.mark_read(p, body.ids)
