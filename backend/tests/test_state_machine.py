import pytest

from app.core.auth import Principal, Role
from app.core.errors import InvalidTransition
from app.intake import state_machine as SM
from app.intake.enums import ApplicationStatus as S

OWNER = Principal("u1", Role.BORROWER)
UW = Principal("uw", Role.UNDERWRITER)


@pytest.mark.parametrize("src,dst", [
    (S.DRAFT, S.SUBMITTED), (S.DRAFT, S.WITHDRAWN), (S.DRAFT, S.EXPIRED),
    (S.SUBMITTED, S.IN_PROCESSING), (S.SUBMITTED, S.WITHDRAWN), (S.IN_PROCESSING, S.WITHDRAWN),
])
def test_allowed(src, dst):
    assert SM.can_transition(src, dst)


@pytest.mark.parametrize("src,dst", [
    (S.SUBMITTED, S.DRAFT), (S.WITHDRAWN, S.DRAFT), (S.EXPIRED, S.SUBMITTED),
    (S.IN_PROCESSING, S.SUBMITTED), (S.DRAFT, S.IN_PROCESSING),
])
def test_disallowed(src, dst):
    assert not SM.can_transition(src, dst)


def test_terminal_states():
    assert SM.TERMINAL == {S.WITHDRAWN, S.EXPIRED, S.DECLINED}
    assert S.APPROVED not in SM.TERMINAL and S.APPROVED in SM.ACTIVE  # an approval still occupies the duplicate slot


def test_decisions_are_system_only():
    from app.core.auth import Principal, Role
    for st in (S.SUBMITTED, S.IN_PROCESSING):
        assert SM.can_transition(st, S.APPROVED) and SM.can_transition(st, S.DECLINED)
        assert "approve" not in SM.allowed_actions(st, Principal("uw", Role.UNDERWRITER), is_owner=False)
    assert not SM.can_transition(S.ON_HOLD, S.APPROVED)  # a compliance hold blocks any decision
    assert SM.can_transition(S.APPROVED, S.SANCTIONED) and SM.can_transition(S.SANCTIONED, S.WITHDRAWN)  # cooling-off exit
    assert S.SANCTIONED in SM.ACTIVE and S.SANCTIONED not in SM.TERMINAL


def test_resolve_rejects_bad_action():
    with pytest.raises(InvalidTransition):
        SM.resolve("submit", S.SUBMITTED)


def test_actions_by_role():
    assert SM.allowed_actions(S.DRAFT, OWNER, is_owner=True) == ["edit", "submit", "withdraw"]
    assert SM.allowed_actions(S.SUBMITTED, OWNER, is_owner=True) == ["withdraw"]
    assert SM.allowed_actions(S.SUBMITTED, UW, is_owner=False) == ["withdraw", "handoff", "hold"]
    assert SM.allowed_actions(S.WITHDRAWN, UW, is_owner=False) == []
