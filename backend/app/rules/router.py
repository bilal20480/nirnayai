"""HTTP layer for the credit policy rules engine (Feature 9)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.rules.service import RulesService

router = APIRouter(prefix="/api/v1", tags=["rules"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> RulesService:
    return request.app.state.container.rules


Svc = Annotated[RulesService, Depends(svc)]


class RuleIn(BaseModel):
    code: str = Field(max_length=48)
    title: str = Field(max_length=120)
    category: str = "OTHER"
    outcome: Literal["KNOCKOUT", "DEVIATION", "REFER", "CONDITION"]
    authority: Literal["UNDERWRITER", "CREDIT_MANAGER", "CREDIT_HEAD"] | None = None
    when: str | None = Field(default=None, max_length=600)
    fires_if: str = Field(max_length=600)
    message: str = Field(max_length=300)
    basis: str | None = Field(default=None, max_length=200)

    def as_rule(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class RulesIn(BaseModel):
    rules: list[RuleIn] = Field(max_length=300)
    note: str | None = Field(default=None, max_length=500)
    based_on: str | None = None


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=1000)


@router.get("/applications/{app_id}/rules", summary="Policy rule outcome, trace and conditions (staff)")
def evaluate(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get(p, app_id)


@router.get("/applications/{app_id}/rules/history", summary="Rule evaluation snapshots (staff)")
def history(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.history(p, app_id)


@router.post("/applications/{app_id}/rules/deviations/{code}/approve", summary="Approve a deviation at your authority level")
def approve_deviation(app_id: uuid.UUID, code: str, body: NoteIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.approve_deviation(p, app_id, code, body.note)


@router.get("/rules/facts", summary="Facts available to rule authors")
def facts(p: PrincipalDep, s: Svc) -> list[dict[str, str]]:
    s._staff(p)
    return s.fact_schema()


@router.get("/rules/sets", summary="Rule set versions")
def list_sets(p: PrincipalDep, s: Svc) -> list[dict[str, Any]]:
    return s.list_sets(p)


@router.get("/rules/sets/{version}", summary="One rule set with its rules")
def get_set(version: str, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.get_set(p, version)


@router.post("/rules/validate", summary="Static check of rules (parse, types, facts) without saving")
def validate(body: RulesIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    s._staff(p)
    return s.validate([r.as_rule() for r in body.rules])


@router.post("/rules/sets", status_code=201, summary="Admin: save a new draft rule set")
def create(body: RulesIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.create_draft(p, [r.as_rule() for r in body.rules], body.note, body.based_on)


@router.post("/rules/sets/{version}/submit", summary="Admin: submit a draft for approval")
def submit(version: str, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.submit(p, version)


@router.post("/rules/sets/{version}/approve", summary="Admin (not the author): activate a submitted rule set")
def approve(version: str, body: NoteIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.approve(p, version, body.note)


@router.post("/rules/sets/{version}/reject", summary="Admin: reject a submitted rule set")
def reject(version: str, body: NoteIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.reject(p, version, body.note)


@router.post("/rules/sets/{version}/simulate", summary="Back-test a rule set against the latest facts of every application")
def simulate(version: str, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.simulate(p, version=version)
