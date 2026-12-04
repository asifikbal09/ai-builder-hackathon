"""Tests for the Section 9 Incident Lifecycle State Machine."""

import pytest

from app.domain.lifecycle import (
    InvalidStateTransitionError,
    LifecycleError,
    UnverifiedClosureError,
    validate_transition,
)
from app.domain.models import IncidentStatus


def test_happy_path_forward_transitions() -> None:
    chain = [
        (IncidentStatus.DETECTED, IncidentStatus.ATTRIBUTING),
        (IncidentStatus.ATTRIBUTING, IncidentStatus.ATTRIBUTED),
        (IncidentStatus.ATTRIBUTED, IncidentStatus.PLANNING),
        (IncidentStatus.PLANNING, IncidentStatus.AWAITING_APPROVAL),
        (IncidentStatus.AWAITING_APPROVAL, IncidentStatus.EXECUTING),
        (IncidentStatus.EXECUTING, IncidentStatus.VERIFYING),
    ]
    for src, dst in chain:
        res = validate_transition(src, dst)
        assert res.previous_status == src
        assert res.new_status == dst

    closed = validate_transition(
        IncidentStatus.VERIFYING,
        IncidentStatus.RESOLVED,
        recovery_verified=True,
        closure_recorded=True,
    )
    assert closed.new_status == IncidentStatus.RESOLVED


def test_closure_without_verification_is_refused() -> None:
    with pytest.raises(UnverifiedClosureError):
        validate_transition(
            IncidentStatus.VERIFYING,
            IncidentStatus.RESOLVED,
            recovery_verified=False,
            closure_recorded=True,
        )

    with pytest.raises(UnverifiedClosureError):
        validate_transition(
            IncidentStatus.EXECUTING,
            IncidentStatus.RESOLVED,
            recovery_verified=True,
            closure_recorded=True,
        )


def test_invalid_jump_is_impossible() -> None:
    with pytest.raises(InvalidStateTransitionError) as exc_info:
        validate_transition(IncidentStatus.DETECTED, IncidentStatus.EXECUTING)
    assert exc_info.value.code == "INVALID_STATE_TRANSITION"


def test_return_paths_require_reason() -> None:
    for src, dst in [
        (IncidentStatus.VERIFYING, IncidentStatus.PLANNING),
        (IncidentStatus.ESCALATED, IncidentStatus.PLANNING),
        (IncidentStatus.RESOLVED, IncidentStatus.ATTRIBUTING),
    ]:
        with pytest.raises(LifecycleError) as exc_info:
            validate_transition(src, dst)
        assert exc_info.value.code == "TRANSITION_REASON_REQUIRED"

        res = validate_transition(src, dst, reason="Indicator did not recover after rollback")
        assert res.new_status == dst
