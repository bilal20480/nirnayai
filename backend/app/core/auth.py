"""Caller identity.

Feature 1 uses a *development* identity provider: the caller states who they are in the
``X-User-Id`` and ``X-User-Role`` headers. This keeps every authorisation rule real and
testable (borrowers only see their own cases, staff see the queue) while the proper login
feature (OTP / SSO + JWT) is built later. Only this module changes when that lands.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from fastapi import Header

from app.core.errors import Forbidden, Unauthorized


class Role(StrEnum):
    BORROWER = "borrower"
    UNDERWRITER = "underwriter"
    CREDIT_MANAGER = "credit_manager"  # delegated sanctioning authority level 2
    ADMIN = "admin"
    VALUER = "valuer"  # empanelled external valuer: sees only their own assignments


STAFF_ROLES = frozenset({Role.UNDERWRITER, Role.CREDIT_MANAGER, Role.ADMIN})
_USER_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    role: Role

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES


def current_principal(
    x_user_id: str | None = Header(default=None),
    x_user_role: str | None = Header(default=None),
) -> Principal:
    if not x_user_id or not _USER_ID.match(x_user_id):
        raise Unauthorized("Send a valid X-User-Id header (development authentication).")
    try:
        role = Role((x_user_role or "borrower").lower())
    except ValueError as exc:
        raise Unauthorized(f"Unknown role '{x_user_role}'.") from exc
    return Principal(user_id=x_user_id, role=role)


def require_staff(p: Principal) -> None:
    if not p.is_staff:
        raise Forbidden("Only underwriters and admins can do this.")
