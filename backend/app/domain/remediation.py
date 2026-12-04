"""Pure-domain Recovery Ladder, Safety Chain (Chain of Responsibility) & Verification (R4, R5, R6, R11, R12).

Zero framework, database, or HTTP imports (enforced by test_architecture.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from app.domain.models import AutonomyLevel, IdempotencyClass, LadderLevel

DEFAULT_HUMAN_COOLDOWN = timedelta(minutes=30)


@dataclass(frozen=True)
class ProposedActionSpec:
    step_order: int
    ladder_level: LadderLevel
    target_mesh_object_id: str | None
    idempotency_class: IdempotencyClass
    reversibility_assessment: str
    blast_radius_scope: str
    requires_approval: bool
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SafetyContext:
    incident_status: str
    autonomy_level: AutonomyLevel
    ladder_level: LadderLevel
    idempotency_class: IdempotencyClass
    requires_approval: bool
    approval_state: str
    approved_role: str | None
    kill_switch_enabled: bool
    now_utc: datetime
    target_self_heal_enabled: bool = False
    is_direct_patch: bool = False
    causal_change_is_emergency: bool = False
    recent_human_author: str | None = None
    recent_human_changed_at: datetime | None = None
    human_cooldown: timedelta = DEFAULT_HUMAN_COOLDOWN


@dataclass(frozen=True)
class SafetyDecision:
    allowed: bool
    refused_by_guard: str | None = None
    error_code: str | None = None
    message: str | None = None
    detail: str | None = None


class SafetyGuard(Protocol):
    """Chain of Responsibility handler for pre-execution safety checks."""

    @property
    def name(self) -> str: ...

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None: ...


class KillSwitchGuard:
    name = "KillSwitchGuard"

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if ctx.kill_switch_enabled:
            return SafetyDecision(
                allowed=False,
                refused_by_guard=self.name,
                error_code="KILL_SWITCH_ACTIVE",
                message="Execution blocked because global_kill_switch is enabled.",
                detail=f"Disable global_kill_switch before executing actions. Incident remains in {ctx.incident_status}.",
            )
        return None


class EmergencyChangeFreezeGuard:
    name = "EmergencyChangeFreezeGuard"

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if ctx.causal_change_is_emergency and ctx.approval_state != "approved":
            return SafetyDecision(
                allowed=False,
                refused_by_guard=self.name,
                error_code="EMERGENCY_CHANGE_PROTECTED",
                message="Target change is marked as an active emergency hotfix and cannot be auto-reverted.",
                detail=(
                    f"Explicit human approval is required to override an emergency change. "
                    f"Incident remains in {ctx.incident_status}."
                ),
            )
        return None


class SelfHealConflictGuard:
    name = "SelfHealConflictGuard"

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if ctx.target_self_heal_enabled and ctx.is_direct_patch:
            return SafetyDecision(
                allowed=False,
                refused_by_guard=self.name,
                error_code="GITOPS_SELF_HEAL_CONFLICT",
                message="Direct cluster patch refused: target has GitOps self-heal enabled.",
                detail=(
                    "ArgoCD/GitOps controller will overwrite direct patches. "
                    "Submit a GitOps revert commit instead."
                ),
            )
        return None


class RecentHumanChangeGuard:
    name = "RecentHumanChangeGuard"

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if (
            ctx.recent_human_author
            and ctx.recent_human_changed_at is not None
            and ctx.approval_state != "approved"
        ):
            age = ctx.now_utc - ctx.recent_human_changed_at
            if timedelta(0) <= age <= ctx.human_cooldown:
                return SafetyDecision(
                    allowed=False,
                    refused_by_guard=self.name,
                    error_code="RECENT_HUMAN_CHANGE",
                    message="Target was changed by a human too recently for automatic action.",
                    detail=(
                        f"Changed by {ctx.recent_human_author} at {ctx.recent_human_changed_at.isoformat()}. "
                        f"Incident remains in {ctx.incident_status}; request human review instead."
                    ),
                )
        return None


class ApprovalGuard:
    name = "ApprovalGuard"

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if ctx.approval_state == "approved":
            return None
        # L3 allows idempotent, non-approval-forced actions without human approval.
        if (
            ctx.autonomy_level == AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS
            and ctx.idempotency_class == IdempotencyClass.IDEMPOTENT
            and not ctx.requires_approval
        ):
            return None
        if ctx.requires_approval or ctx.autonomy_level != AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS:
            return SafetyDecision(
                allowed=False,
                refused_by_guard=self.name,
                error_code="APPROVAL_REQUIRED",
                message="Action requires human approval that has not been granted.",
                detail=(
                    f"Required approver role: sre-oncall. Incident remains in {ctx.incident_status}."
                ),
            )
        return None


class IrreversibleActionGuard:
    name = "IrreversibleActionGuard"
    _ALLOWED_LEAD_ROLES = frozenset({"sre-lead", "oncall-lead", "incident-commander"})

    def evaluate(self, ctx: SafetyContext) -> SafetyDecision | None:
        if ctx.idempotency_class == IdempotencyClass.IRREVERSIBLE:
            role = (ctx.approved_role or "").strip().lower()
            if ctx.approval_state != "approved" or role not in self._ALLOWED_LEAD_ROLES:
                return SafetyDecision(
                    allowed=False,
                    refused_by_guard=self.name,
                    error_code="APPROVAL_REQUIRED",
                    message="Irreversible action requires approval from an incident-commander or sre-lead.",
                    detail=f"Current approval_state={ctx.approval_state}, role={ctx.approved_role}.",
                )
        return None


DEFAULT_SAFETY_CHAIN: tuple[SafetyGuard, ...] = (
    KillSwitchGuard(),
    EmergencyChangeFreezeGuard(),
    SelfHealConflictGuard(),
    RecentHumanChangeGuard(),
    ApprovalGuard(),
    IrreversibleActionGuard(),
)


def run_safety_chain(
    ctx: SafetyContext,
    guards: tuple[SafetyGuard, ...] = DEFAULT_SAFETY_CHAIN,
) -> SafetyDecision:
    """Execute the Safety Chain in order; return first refusal or allowed=True."""
    for guard in guards:
        decision = guard.evaluate(ctx)
        if decision is not None and not decision.allowed:
            return decision
    return SafetyDecision(allowed=True)


def propose_recovery_plan(
    *,
    service_id: str,
    failure_mode: str,
    abstained: bool,
    target_mesh_object_id: str | None,
    change_event_id: str | None,
    field_name: str | None,
    previous_value: str | None,
    current_value: str | None,
    autonomy_level: AutonomyLevel,
    self_heal_enabled: bool = False,
) -> tuple[ProposedActionSpec, ...]:
    """Generate a lowest-blast-radius recovery ladder plan with safety classifications."""
    if abstained or failure_mode == "unknown":
        return (
            ProposedActionSpec(
                step_order=1,
                ladder_level=LadderLevel.ESCALATE,
                target_mesh_object_id=target_mesh_object_id,
                idempotency_class=IdempotencyClass.IDEMPOTENT,
                reversibility_assessment="Non-mutating escalation to human on-call.",
                blast_radius_scope=f"service:{service_id}",
                requires_approval=False,
                params={"reason": f"Abstained or unknown failure_mode ({failure_mode})"},
            ),
        )

    if failure_mode == "mesh_rate_limited":
        return (
            ProposedActionSpec(
                step_order=1,
                ladder_level=LadderLevel.FALL_BACK,
                target_mesh_object_id=target_mesh_object_id,
                idempotency_class=IdempotencyClass.IDEMPOTENT,
                reversibility_assessment="Reversible via rate-limit policy update.",
                blast_radius_scope=f"service:{service_id}",
                requires_approval=autonomy_level != AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS,
                params={"strategy": "shed_gracefully_and_adjust_token_bucket"},
            ),
        )

    if target_mesh_object_id or change_event_id:
        return (
            ProposedActionSpec(
                step_order=1,
                ladder_level=LadderLevel.ROLL_BACK,
                target_mesh_object_id=target_mesh_object_id,
                idempotency_class=IdempotencyClass.IDEMPOTENT,
                reversibility_assessment=(
                    f"Reversible GitOps revert of {field_name or 'config'} "
                    f"({current_value} -> {previous_value})."
                ),
                blast_radius_scope=target_mesh_object_id or f"service:{service_id}",
                requires_approval=autonomy_level != AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS,
                params={
                    "execution_mode": "gitops_revert",
                    "self_heal_enabled": self_heal_enabled,
                    "change_event_id": change_event_id,
                    "field": field_name,
                    "restore_value": previous_value,
                    "from_value": current_value,
                },
            ),
        )

    return (
        ProposedActionSpec(
            step_order=1,
            ladder_level=LadderLevel.CIRCUIT_BREAK,
            target_mesh_object_id=target_mesh_object_id,
            idempotency_class=IdempotencyClass.NON_IDEMPOTENT,
            reversibility_assessment="Reversible by removing circuit-breaker override.",
            blast_radius_scope=f"service:{service_id}",
            requires_approval=True,
            params={"failure_mode": failure_mode},
        ),
        ProposedActionSpec(
            step_order=2,
            ladder_level=LadderLevel.ESCALATE,
            target_mesh_object_id=None,
            idempotency_class=IdempotencyClass.IDEMPOTENT,
            reversibility_assessment="Non-mutating escalation to owning service team.",
            blast_radius_scope=f"service:{service_id}",
            requires_approval=False,
            params={"reason": f"No reversible config change found for {failure_mode}."},
        ),
    )


@dataclass(frozen=True)
class VerificationDecision:
    cause_removed: bool
    symptom_resolved: bool
    fully_verified: bool
    summary: str


def evaluate_recovery_verification(
    *,
    cause_removed: bool,
    symptom_resolved: bool,
    post_sli: float | None = None,
    objective: float | None = None,
) -> VerificationDecision:
    """Evaluate cause_removed and symptom_resolved independently (R6, R12)."""
    effective_symptom_resolved = symptom_resolved
    if post_sli is not None and objective is not None and post_sli < objective:
        effective_symptom_resolved = False

    fully = cause_removed and effective_symptom_resolved
    if fully:
        summary = "Both cause_removed and symptom_resolved verified; ready for human closure."
    elif cause_removed and not effective_symptom_resolved:
        summary = (
            "Cause removed, but symptom is NOT yet resolved (secondary failure or lag); "
            "closure blocked until symptom_resolved is verified."
        )
    elif not cause_removed and effective_symptom_resolved:
        summary = (
            "Symptom subsided, but root cause has NOT been confirmed removed; "
            "closure blocked to prevent recurrence."
        )
    else:
        summary = "Neither cause_removed nor symptom_resolved verified; recovery incomplete."

    return VerificationDecision(
        cause_removed=cause_removed,
        symptom_resolved=effective_symptom_resolved,
        fully_verified=fully,
        summary=summary,
    )
