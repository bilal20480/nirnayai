"""HTTP layer for monitoring (Feature 15)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.core.auth import Principal, current_principal
from app.core.errors import Forbidden
from app.monitoring.service import MonitoringService

router = APIRouter(prefix="/api/v1", tags=["monitoring"])
PrincipalDep = Annotated[Principal, Depends(current_principal)]


def svc(request: Request) -> MonitoringService:
    return request.app.state.container.monitoring


Svc = Annotated[MonitoringService, Depends(svc)]


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class SimIn(BaseModel):
    kind: Literal["SCORE_DROP", "LOAN_STACKING"]


@router.get("/monitoring/summary", summary="Last monitoring run and active alert counts")
def summary(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.summary(p)


@router.get("/monitoring/model", summary="Score PSI, characteristic CSI, grade mix, weekly decision mix")
def model(p: PrincipalDep, s: Svc, window_days: Annotated[int, Query()] = 90) -> dict[str, Any]:
    return s.model(p, window_days)


@router.get("/monitoring/ops", summary="Outbox, jobs, document processing, SLA health")
def ops(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.ops(p)


@router.get("/monitoring/portfolio", summary="Early-warning status of every approved / sanctioned loan")
def portfolio(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.portfolio(p)


@router.get("/applications/{app_id}/monitoring", summary="Early-warning signals and alerts for one case")
def loan(app_id: uuid.UUID, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.loan(p, app_id)


@router.get("/monitoring/alerts", summary="Alerts (status=ACTIVE|OPEN|ACKNOWLEDGED|RESOLVED, scope=MODEL|OPS|LOAN)")
def alerts(p: PrincipalDep, s: Svc, status: str | None = "ACTIVE", scope: str | None = None) -> dict[str, Any]:
    return s.alerts(p, status, scope)


@router.post("/monitoring/alerts/{alert_id}/ack", summary="Acknowledge an alert")
def ack(alert_id: uuid.UUID, body: NoteIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.act(p, alert_id, "ack", body.note)


@router.post("/monitoring/alerts/{alert_id}/resolve", summary="Resolve an alert with a note")
def resolve(alert_id: uuid.UUID, body: NoteIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    return s.act(p, alert_id, "resolve", body.note)


@router.post("/monitoring/run", summary="Admin: run a monitoring cycle now")
def run(p: PrincipalDep, s: Svc) -> dict[str, Any]:
    if p.role.value != "admin":
        raise Forbidden("Only an administrator can run monitoring on demand.")
    return s.run_cycle("manual")


@router.post("/dev/monitoring/simulate/{app_id}", tags=["dev"], summary="DEV ONLY: simulate a worse bureau refresh for a loan")
def simulate(app_id: uuid.UUID, body: SimIn, p: PrincipalDep, s: Svc) -> dict[str, Any]:
    if not p.is_staff:
        raise Forbidden("Staff only.")
    return s.simulate(app_id, body.kind)
