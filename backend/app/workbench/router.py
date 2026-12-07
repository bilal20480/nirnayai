"""HTTP layer for the underwriter workbench (Feature 11)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.workbench.service import WorkbenchService

router = APIRouter(prefix="/api/v1", tags=["workbench"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> WorkbenchService:
    return request.app.state.container.workbench


Svc = Annotated[WorkbenchService, Depends(svc)]


class AssignIn(BaseModel):
    assignee: str | None = Field(default=None, max_length=64)


class TaskIn(BaseModel):
    kind: Literal["QUERY", "TASK"]
    title: str = Field(max_length=200)
    detail: str | None = Field(default=None, max_length=4000)
    due_days: int | None = Field(default=None, ge=1, le=30)
    assignee: str | None = Field(default=None, max_length=64)


class TextIn(BaseModel):
    text: str = Field(max_length=4000)


class CloseIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)
    cancel: bool = False


class MemberIn(BaseModel):
    active: bool | None = None
    capacity: int | None = Field(default=None, ge=0, le=500)


@router.get("/workbench/queue", summary="Work queue ordered by virtual deadline (keyset pagination)")
def queue(p: PrincipalDep, s: Svc, view: Annotated[str, Query()] = "mine", cursor: str | None = None,
          limit: Annotated[int, Query(ge=1, le=100)] = 25) -> dict[str, Any]:
    return s.queue(p, view, cursor, limit)


@router.get("/workbench/summary", summary="Counts per view, my stages, SLA met")
def summary(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.summary(p)


@router.get("/workbench/team", summary="Roster with open-case load")
def team(p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.team(p)


@router.patch("/workbench/team/{user_id}", summary="Admin: activate / deactivate or change capacity")
def update_member(user_id: str, body: MemberIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.update_member(p, user_id, body.active, body.capacity)


@router.get("/applications/{app_id}/workbench", summary="Readiness checklist, SLA, assignee and next actions")
def case(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.case(p, app_id)


@router.post("/applications/{app_id}/assign", summary="Claim (yourself), release (null) or reassign (credit manager+)")
def assign(app_id: uuid.UUID, body: AssignIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.assign(p, app_id, body.assignee)


@router.get("/applications/{app_id}/tasks", summary="Queries and tasks (borrowers see their queries only)")
def tasks(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.tasks(p, app_id)


@router.post("/applications/{app_id}/tasks", status_code=201, summary="Raise a borrower query (pauses the SLA) or an internal task")
def create_task(app_id: uuid.UUID, body: TaskIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.create_task(p, app_id, body.kind, body.title, body.detail, body.due_days, body.assignee)


@router.post("/tasks/{task_id}/respond", summary="Borrower: reply to a query")
def respond(task_id: uuid.UUID, body: TextIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.respond(p, task_id, body.text)


@router.post("/tasks/{task_id}/close", summary="Staff: close or cancel a query / task")
def close(task_id: uuid.UUID, body: CloseIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.close_task(p, task_id, body.note, body.cancel)


@router.post("/applications/{app_id}/notes", status_code=201, summary="Add an internal note (append-only)")
def add_note(app_id: uuid.UUID, body: TextIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.add_note(p, app_id, body.text)


@router.get("/applications/{app_id}/timeline", summary="Everything that happened on the case, merged in time order")
def timeline(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.timeline(p, app_id)
