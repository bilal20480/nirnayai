"""Application lifecycle.

Allowed moves are a dict of sets, so checking a move is one hash lookup: O(1) time,
O(S + T) space. Later features extend ``TRANSITIONS`` with their own stages; nothing else
in the intake code needs to change.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.auth import Principal
from app.core.errors import InvalidTransition
from app.intake.enums import ApplicationStatus as S


@dataclass(frozen=True, slots=True)
class Action:
    name: str
    target: S
    staff_only: bool = False
    owner_only: bool = False
    system_only: bool = False


# action name -> (allowed source states, target)
ACTIONS: dict[str, tuple[frozenset[S], Action]] = {
    "submit": (frozenset({S.DRAFT}), Action("submit", S.SUBMITTED, owner_only=True)),
    "withdraw": (frozenset({S.DRAFT, S.SUBMITTED, S.IN_PROCESSING, S.APPROVED, S.SANCTIONED}), Action("withdraw", S.WITHDRAWN)),  # APPROVED: offer turned down; SANCTIONED: cooling-off exit
    "handoff": (frozenset({S.SUBMITTED}), Action("handoff", S.IN_PROCESSING, staff_only=True)),
    "expire": (frozenset({S.DRAFT}), Action("expire", S.EXPIRED, system_only=True)),
    "hold": (frozenset({S.SUBMITTED, S.IN_PROCESSING}), Action("hold", S.ON_HOLD, staff_only=True)),
    "release": (frozenset({S.ON_HOLD}), Action("release", S.IN_PROCESSING, staff_only=True)),
    # Feature 10: only the decision service moves a case here (delegated authority checks live there)
    "approve": (frozenset({S.SUBMITTED, S.IN_PROCESSING}), Action("approve", S.APPROVED, system_only=True)),
    "decline": (frozenset({S.SUBMITTED, S.IN_PROCESSING}), Action("decline", S.DECLINED, system_only=True)),
    # Feature 13: an approval whose offer was not accepted in time lapses
    "lapse": (frozenset({S.APPROVED}), Action("lapse", S.EXPIRED, system_only=True)),
    # Feature 14: the borrower signed the sanction letter and KFS
    "sanction": (frozenset({S.APPROVED}), Action("sanction", S.SANCTIONED, system_only=True)),
}

TRANSITIONS: dict[S, frozenset[S]] = {s: frozenset() for s in S}
for _sources, _action in ACTIONS.values():
    for _s in _sources:
        TRANSITIONS[_s] = TRANSITIONS[_s] | {_action.target}

TERMINAL = frozenset(s for s, targets in TRANSITIONS.items() if not targets)
EDITABLE = frozenset({S.DRAFT})
# Cases that still "occupy" a borrower+property slot for duplicate detection.
ACTIVE = frozenset({S.DRAFT, S.SUBMITTED, S.IN_PROCESSING, S.ON_HOLD, S.APPROVED, S.SANCTIONED})


def can_transition(src: S, dst: S) -> bool:
    return dst in TRANSITIONS[src]


def resolve(action_name: str, current: S) -> Action:
    sources, action = ACTIONS[action_name]
    if current not in sources:
        raise InvalidTransition(
            f"Cannot {action_name} an application that is {current.value.replace('_', ' ').lower()}.",
            extra={"current_status": current.value},
        )
    return action


def allowed_actions(current: S, principal: Principal, *, is_owner: bool) -> list[str]:
    out = []
    for name, (sources, action) in ACTIONS.items():
        if current not in sources or action.system_only:
            continue
        if action.staff_only and not principal.is_staff:
            continue
        if action.owner_only and not is_owner:
            continue
        if not action.staff_only and not action.owner_only and not (is_owner or principal.is_staff):
            continue
        out.append(name)
    if current in EDITABLE and is_owner:
        out.insert(0, "edit")
    return out
