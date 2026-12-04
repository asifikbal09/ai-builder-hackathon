"""Section 9 Incident Lifecycle State Machine (pure domain core, zero framework imports)."""

from dataclasses import dataclass

from app.domain.models import IncidentStatus


class LifecycleError(Exception):
    """Base error for invalid incident lifecycle transitions."""

    def __init__(self, code: str, message: str, detail: str) -> None:
        self.code = code
        self.message = message
        self.detail = detail
        super().__init__(message)


class InvalidStateTransitionError(LifecycleError):
    def __init__(
        self,
        current: IncidentStatus,
        target: IncidentStatus,
        allowed: frozenset[IncidentStatus],
    ) -> None:
        allowed_str = ", ".join(sorted(s.value for s in allowed)) or "none"
        super().__init__(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition incident from {current.value} to {target.value}.",
            detail=(
                f"Current status is {current.value}; allowed next statuses: {allowed_str}. "
                "Prior state retained."
            ),
        )


class UnverifiedClosureError(LifecycleError):
    def __init__(self, current: IncidentStatus) -> None:
        super().__init__(
            code="CLOSURE_REQUIRES_VERIFICATION",
            message="Incident cannot be closed without recorded recovery verification.",
            detail=(
                f"Current status is {current.value}. Record recovery verification in VERIFYING "
                "before attempting closure."
            ),
        )


ALLOWED_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = {
    IncidentStatus.DETECTED: frozenset({IncidentStatus.ATTRIBUTING}),
    IncidentStatus.ATTRIBUTING: frozenset({IncidentStatus.ATTRIBUTED, IncidentStatus.NEEDS_REVIEW}),
    IncidentStatus.ATTRIBUTED: frozenset({IncidentStatus.PLANNING, IncidentStatus.NEEDS_REVIEW}),
    IncidentStatus.NEEDS_REVIEW: frozenset({IncidentStatus.ATTRIBUTING}),
    IncidentStatus.PLANNING: frozenset(
        {
            IncidentStatus.AWAITING_APPROVAL,
            IncidentStatus.EXECUTING,
            IncidentStatus.ESCALATED,
        }
    ),
    IncidentStatus.AWAITING_APPROVAL: frozenset(
        {IncidentStatus.EXECUTING, IncidentStatus.NEEDS_REVIEW, IncidentStatus.ESCALATED}
    ),
    IncidentStatus.EXECUTING: frozenset({IncidentStatus.VERIFYING, IncidentStatus.ESCALATED}),
    IncidentStatus.VERIFYING: frozenset(
        {IncidentStatus.RESOLVED, IncidentStatus.PLANNING, IncidentStatus.ESCALATED}
    ),
    IncidentStatus.ESCALATED: frozenset({IncidentStatus.PLANNING}),
    IncidentStatus.RESOLVED: frozenset({IncidentStatus.ATTRIBUTING}),
}

REASON_REQUIRED_TRANSITIONS: frozenset[tuple[IncidentStatus, IncidentStatus]] = frozenset(
    {
        (IncidentStatus.ATTRIBUTED, IncidentStatus.NEEDS_REVIEW),
        (IncidentStatus.VERIFYING, IncidentStatus.PLANNING),
        (IncidentStatus.ESCALATED, IncidentStatus.PLANNING),
        (IncidentStatus.RESOLVED, IncidentStatus.ATTRIBUTING),
    }
)


@dataclass(frozen=True)
class TransitionResult:
    previous_status: IncidentStatus
    new_status: IncidentStatus
    reason: str | None = None


def validate_transition(
    current: IncidentStatus,
    target: IncidentStatus,
    *,
    recovery_verified: bool = False,
    closure_recorded: bool = False,
    reason: str | None = None,
) -> TransitionResult:
    """Validate and return a Section 9 state transition, or raise LifecycleError."""
    if target == IncidentStatus.RESOLVED and (
        current != IncidentStatus.VERIFYING or not recovery_verified or not closure_recorded
    ):
        raise UnverifiedClosureError(current)

    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStateTransitionError(current, target, allowed)

    if (current, target) in REASON_REQUIRED_TRANSITIONS and not (reason and reason.strip()):
        raise LifecycleError(
            code="TRANSITION_REASON_REQUIRED",
            message=f"Transition {current.value} -> {target.value} requires a recorded reason.",
            detail="Supply a non-empty reason so prior history and intent are preserved.",
        )

    return TransitionResult(previous_status=current, new_status=target, reason=reason)
