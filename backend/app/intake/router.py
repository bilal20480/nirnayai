"""HTTP layer for intake. Thin: parse/validate, call the service, set ETag."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import JSONResponse

from app.core.auth import Principal, current_principal
from app.core.idempotency import IdempotencyStore, request_fingerprint
from app.intake import policy as P
from app.intake import schemas as SC
from app.intake.enums import (
    INDIAN_STATES,
    PURPOSES_BY_PRODUCT,
    REQUIRED_CONSENTS,
    ApplicationStatus,
    Channel,
    ConsentPurpose,
    Education,
    EmploymentType,
    Gender,
    MaritalStatus,
    ObligationType,
    Occupancy,
    OrganisationType,
    Product,
    Profession,
    PropertyType,
    Relationship,
    ResidenceType,
    TransactionType,
    label,
)
from app.intake.service import IntakeService, parse_if_match

router = APIRouter(prefix="/api/v1", tags=["intake"])

PrincipalDep = Annotated[Principal, Depends(current_principal)]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def svc(request: Request) -> IntakeService:
    return request.app.state.intake


def idem(request: Request) -> IdempotencyStore:
    return request.app.state.idempotency


ServiceDep = Annotated[IntakeService, Depends(svc)]


def _with_etag(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"ETag": f'"v{body["version"]}"'})


# ---------------------------------------------------------------- applications
@router.post("/applications", status_code=201, summary="Create a draft application")
def create_application(data: SC.CreateApplicationIn, p: PrincipalDep, s: ServiceDep) -> JSONResponse:
    body = s.create(p, data)
    return JSONResponse(body, status_code=201, headers={"ETag": f'"v{body["version"]}"', "Location": f"/api/v1/applications/{body['id']}"})


@router.get("/applications", summary="List applications (keyset pagination)")
def list_applications(
    p: PrincipalDep, s: ServiceDep,
    status: ApplicationStatus | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    case_no: Annotated[str | None, Query(max_length=20)] = None,
    pan: Annotated[str | None, Query(max_length=10)] = None,
) -> dict[str, Any]:
    return s.list(p, status=status, cursor=cursor, limit=limit, case_no=case_no, pan=pan)


@router.get("/applications/{app_id}", summary="Get one application (sensitive fields masked)")
def get_application(app_id: uuid.UUID, p: PrincipalDep, s: ServiceDep) -> JSONResponse:
    return _with_etag(s.get(p, app_id))


@router.patch("/applications/{app_id}/sections/loan", summary="Autosave loan details")
def patch_loan(app_id: uuid.UUID, data: SC.LoanSectionIn, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.patch_loan(p, app_id, parse_if_match(if_match), data))


@router.patch("/applications/{app_id}/sections/property", summary="Autosave property details")
def patch_property(app_id: uuid.UUID, data: SC.PropertySectionIn, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.patch_property(p, app_id, parse_if_match(if_match), data))


@router.post("/applications/{app_id}/applicants", status_code=201, summary="Add a co-applicant")
def add_applicant(app_id: uuid.UUID, data: SC.AddApplicantIn, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.add_applicant(p, app_id, parse_if_match(if_match), data), 201)


@router.delete("/applications/{app_id}/applicants/{applicant_id}", summary="Remove a co-applicant")
def remove_applicant(app_id: uuid.UUID, applicant_id: uuid.UUID, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.remove_applicant(p, app_id, applicant_id, parse_if_match(if_match)))


@router.patch(
    "/applications/{app_id}/applicants/{applicant_id}/sections/{section}",
    summary="Autosave an applicant section: personal | employment | financials",
)
def patch_applicant(
    app_id: uuid.UUID, applicant_id: uuid.UUID, section: str, p: PrincipalDep, s: ServiceDep,
    data: Annotated[dict[str, Any], Body()], if_match: IfMatch = None,
) -> JSONResponse:
    return _with_etag(s.patch_applicant(p, app_id, applicant_id, section, parse_if_match(if_match), data))


@router.post("/applications/{app_id}/consents", status_code=201, summary="Give or withdraw a consent (append-only)")
def record_consent(app_id: uuid.UUID, data: SC.ConsentIn, request: Request, p: PrincipalDep, s: ServiceDep) -> JSONResponse:
    body = s.record_consent(p, app_id, data, ip=request.client.host if request.client else None,
                            user_agent=request.headers.get("user-agent"))
    return _with_etag(body, 201)


@router.get("/applications/{app_id}/precheck", summary="Indicative FOIR / LTV check (no state change)")
def precheck(app_id: uuid.UUID, p: PrincipalDep, s: ServiceDep) -> dict[str, Any]:
    return s.precheck(p, app_id)


@router.post("/applications/{app_id}/submit", summary="Submit (requires If-Match and Idempotency-Key)")
def submit(
    app_id: uuid.UUID, data: SC.SubmitIn, request: Request, p: PrincipalDep, s: ServiceDep,
    if_match: IfMatch = None, idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> JSONResponse:
    store = idem(request)
    endpoint = "submit"
    fingerprint = request_fingerprint("POST", f"/applications/{app_id}/submit", data.model_dump(mode="json"))
    replay = store.claim(p.user_id, endpoint, idempotency_key, fingerprint)
    if replay is not None:
        status, body = replay
        resp = _with_etag(body, status)
        resp.headers["Idempotent-Replayed"] = "true"
        return resp
    try:
        body = s.submit(p, app_id, parse_if_match(if_match))
    except BaseException:
        store.release(p.user_id, endpoint, idempotency_key)  # type: ignore[arg-type]
        raise
    store.complete(p.user_id, endpoint, idempotency_key, 200, body)  # type: ignore[arg-type]
    return _with_etag(body)


@router.post("/applications/{app_id}/withdraw", summary="Withdraw an application")
def withdraw(app_id: uuid.UUID, data: SC.WithdrawIn, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.withdraw(p, app_id, parse_if_match(if_match), data.reason))


@router.post("/applications/{app_id}/handoff", summary="Staff: move a submitted case into processing")
def handoff(app_id: uuid.UUID, data: SC.HandoffIn, p: PrincipalDep, s: ServiceDep, if_match: IfMatch = None) -> JSONResponse:
    return _with_etag(s.handoff(p, app_id, parse_if_match(if_match), data.note))


@router.get("/applications/{app_id}/history", summary="Status timeline")
def history(app_id: uuid.UUID, p: PrincipalDep, s: ServiceDep) -> list[dict[str, Any]]:
    return s.history(p, app_id)


@router.get("/queue/counts", summary="Staff: number of applications per status")
def counts(p: PrincipalDep, s: ServiceDep) -> dict[str, int]:
    return s.counts(p)


# ---------------------------------------------------------------- form configuration
def _options(enum_cls) -> list[dict[str, str]]:
    return [{"value": e.value, "label": label(e.value)} for e in enum_cls]


_FORM_CONFIG: dict[str, Any] = {
    "policy_version": P.POLICY_VERSION,
    "products": [
        {
            "value": prod.value, "label": label(prod.value),
            "purposes": [{"value": pu.value, "label": label(pu.value)} for pu in PURPOSES_BY_PRODUCT[prod]],
            "limits": {
                "min_amount": P.PRODUCT_LIMITS[prod].min_amount_paise // 100,
                "max_amount": P.PRODUCT_LIMITS[prod].max_amount_paise // 100,
                "min_tenure_months": P.PRODUCT_LIMITS[prod].min_tenure_months,
                "max_tenure_months": P.PRODUCT_LIMITS[prod].max_tenure_months,
                "indicative_rate_pa": str(P.PRODUCT_LIMITS[prod].indicative_rate_pa),
            },
        }
        for prod in Product
    ],
    "enums": {
        "channel": _options(Channel), "gender": _options(Gender), "marital_status": _options(MaritalStatus),
        "education": _options(Education), "residence_type": _options(ResidenceType),
        "relationship": _options(Relationship), "employment_type": _options(EmploymentType),
        "organisation_type": _options(OrganisationType), "profession": _options(Profession),
        "obligation_type": _options(ObligationType), "property_type": _options(PropertyType),
        "transaction_type": _options(TransactionType), "occupancy": _options(Occupancy),
        "status": _options(ApplicationStatus),
    },
    "states": list(INDIAN_STATES),
    "max_co_applicants": P.MAX_CO_APPLICANTS,
    "age": {"primary_min": P.PRIMARY_MIN_AGE, "primary_max": P.PRIMARY_MAX_AGE,
            "co_min": P.CO_APPLICANT_MIN_AGE, "co_max": P.CO_APPLICANT_MAX_AGE},
    "consents": {
        "notice_version": P.CONSENT_NOTICE_VERSION,
        "rights": P.CONSENT_RIGHTS_TEXT,
        "purposes": [
            {"value": cp.value, "label": label(cp.value), "notice": P.CONSENT_NOTICES[cp], "required": cp in REQUIRED_CONSENTS}
            for cp in ConsentPurpose
        ],
    },
}


@router.get("/meta/form-config", tags=["meta"], summary="Everything the form needs: options, limits, consent notices")
def form_config(request: Request) -> JSONResponse:
    etag = f'"{P.POLICY_VERSION}"'
    if request.headers.get("if-none-match") == etag:
        return JSONResponse(None, status_code=304, headers={"ETag": etag})
    return JSONResponse(_FORM_CONFIG, headers={"ETag": etag, "Cache-Control": "public, max-age=300"})
