"""One error shape for the whole API: RFC 9457 "problem details".

Every error carries a machine-readable ``code`` and, for validation problems, a list of
``errors`` with a JSON-pointer-like ``field`` so the form can show the message beside the
exact input.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

PROBLEM_JSON = "application/problem+json"


class ApiError(Exception):
    status: int = 400
    code: str = "bad_request"
    title: str = "Bad request"

    def __init__(
        self,
        detail: str,
        *,
        errors: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.errors = errors or []
        self.extra = extra or {}


class NotFound(ApiError):
    status, code, title = 404, "not_found", "Not found"


class Forbidden(ApiError):
    status, code, title = 403, "forbidden", "Forbidden"


class Unauthorized(ApiError):
    status, code, title = 401, "unauthorized", "Unauthorized"


class Conflict(ApiError):
    status, code, title = 409, "conflict", "Conflict"


class VersionConflict(Conflict):
    code, title = "version_conflict", "The application was changed by someone else"


class InvalidTransition(Conflict):
    code, title = "invalid_transition", "This action is not allowed in the current status"


class DuplicateApplication(Conflict):
    code, title = "duplicate_application", "An active application already exists"


class Unprocessable(ApiError):
    status, code, title = 422, "validation_error", "Some details need attention"


class PreconditionRequired(ApiError):
    status, code, title = 428, "precondition_required", "If-Match header is required"


def _problem(status: int, code: str, title: str, detail: str, request: Request, **more: Any) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"https://nirnay.ai/problems/{code}",
        "title": title,
        "status": status,
        "detail": detail,
        "code": code,
        "instance": request.url.path,
    }
    body.update({k: v for k, v in more.items() if v})
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


def _loc_to_field(loc: tuple[Any, ...]) -> str:
    parts = [str(p) for p in loc if p not in ("body", "query", "path", "header")]
    return "/".join(parts)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _problem(exc.status, exc.code, exc.title, exc.detail, request, errors=exc.errors, **exc.extra)

    @app.exception_handler(ValidationError)  # schemas validated inside the service layer
    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError | ValidationError) -> JSONResponse:
        errors = []
        for e in exc.errors():
            msg = str(e.get("msg", "Invalid value"))
            msg = msg.removeprefix("Value error, ")
            errors.append({"field": _loc_to_field(tuple(e.get("loc", ()))), "message": msg, "type": e.get("type")})
        return _problem(422, "validation_error", "Some details need attention",
                        "The request has invalid fields.", request, errors=errors)
