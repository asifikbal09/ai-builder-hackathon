"""Remediation orchestration service: Plans, Approvals, Safety Chain, GitOps Saga + Outbox, Verification & Closure (R4-R6, R11-R12)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.exceptions.errors import (
    ApprovalRequiredError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    RecentHumanChangeError,
)
from app.domain.lifecycle import validate_transition
from app.domain.models import AutonomyLevel, IdempotencyClass, IncidentStatus, LadderLevel
from app.domain.ports import Remediation
from app.domain.remediation import (
    SafetyContext,
    evaluate_recovery_verification,
    propose_recovery_plan,
    run_safety_chain,
)
from app.integrations.remediation.adapters import build_remediation_adapter
from app.modules.catalog.models import ChangeEvent, MeshObject, SloConfig
from app.modules.incidents.models import Incident
from app.modules.incidents.service import get_incident_or_404
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import OperatorCorrection, OutboxEvent, SystemControl
from app.modules.remediation.models import IdempotencyKey, RemediationAction, RemediationPlan
from app.modules.remediation.schemas import RemediationActionCreate, RemediationPlanApproval


async def get_plan_or_404(session: AsyncSession, plan_id: str) -> RemediationPlan:
    stmt = (
        select(RemediationPlan)
        .options(selectinload(RemediationPlan.actions))
        .where(RemediationPlan.id == plan_id)
    )
    plan = (await session.execute(stmt)).scalar_one_or_none()
    if plan is None:
        raise NotFoundError("RemediationPlan", plan_id)
    return plan


async def list_incident_plans(session: AsyncSession, incident_id: str) -> list[RemediationPlan]:
    stmt = (
        select(RemediationPlan)
        .options(selectinload(RemediationPlan.actions))
        .where(RemediationPlan.incident_id == incident_id)
        .order_by(RemediationPlan.created_at.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def create_remediation_plan(
    session: AsyncSession,
    *,
    incident_id: str,
    created_by: str,
    plan_id: str | None = None,
    explicit_actions: list[RemediationActionCreate] | None = None,
) -> RemediationPlan:
    """Propose a recovery ladder plan with safety classifications and advance incident lifecycle."""
    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)
    pid = plan_id or f"PLAN-{uuid.uuid4().hex[:8].upper()}"

    top_attr = incident.attributions[0] if incident.attributions else None
    mesh_obj: MeshObject | None = None
    if top_attr and top_attr.mesh_object_id:
        mesh_obj = await session.get(MeshObject, top_attr.mesh_object_id)

    actions: list[RemediationAction] = []
    if explicit_actions:
        for item in explicit_actions:
            actions.append(
                RemediationAction(
                    id=item.id,
                    plan_id=pid,
                    step_order=item.step_order,
                    ladder_level=item.ladder_level.value,
                    target_mesh_object_id=item.target_mesh_object_id,
                    idempotency_class=item.idempotency_class.value,
                    reversibility_assessment=item.reversibility_assessment,
                    blast_radius_scope=item.blast_radius_scope,
                    requires_approval=item.requires_approval,
                    execution_state="proposed",
                    params=item.params,
                )
            )
    else:
        specs = propose_recovery_plan(
            service_id=incident.service_id,
            failure_mode=top_attr.failure_mode if top_attr else "unknown",
            abstained=incident.status == IncidentStatus.NEEDS_REVIEW.value,
            target_mesh_object_id=top_attr.mesh_object_id if top_attr else None,
            change_event_id=top_attr.change_event_id if top_attr else None,
            field_name=top_attr.field if top_attr else None,
            previous_value=top_attr.previous_value if top_attr else None,
            current_value=top_attr.current_value if top_attr else None,
            autonomy_level=AutonomyLevel(incident.autonomy_level),
            self_heal_enabled=bool(mesh_obj and mesh_obj.self_heal_enabled),
        )
        for spec in specs:
            actions.append(
                RemediationAction(
                    id=f"ACT-{uuid.uuid4().hex[:8].upper()}",
                    plan_id=pid,
                    step_order=spec.step_order,
                    ladder_level=spec.ladder_level.value,
                    target_mesh_object_id=spec.target_mesh_object_id,
                    idempotency_class=spec.idempotency_class.value,
                    reversibility_assessment=spec.reversibility_assessment,
                    blast_radius_scope=spec.blast_radius_scope,
                    requires_approval=spec.requires_approval,
                    execution_state="proposed",
                    params=dict(spec.params),
                )
            )

    only_escalate = all(a.ladder_level == LadderLevel.ESCALATE.value for a in actions)
    needs_approval = any(a.requires_approval for a in actions)
    approval_state = "not_required" if (not needs_approval and not only_escalate) else "pending"

    plan = RemediationPlan(
        id=pid,
        incident_id=incident.id,
        approval_state=approval_state,
        created_by=created_by,
        actions=actions,
    )
    session.add(plan)

    # Advance incident lifecycle: ATTRIBUTED -> PLANNING -> AWAITING_APPROVAL / EXECUTING / ESCALATED.
    cur = IncidentStatus(incident.status)
    if cur == IncidentStatus.ATTRIBUTED:
        cur = validate_transition(cur, IncidentStatus.PLANNING).new_status
    if cur == IncidentStatus.PLANNING:
        if only_escalate:
            cur = validate_transition(cur, IncidentStatus.ESCALATED).new_status
        elif needs_approval:
            cur = validate_transition(cur, IncidentStatus.AWAITING_APPROVAL).new_status
        else:
            cur = validate_transition(cur, IncidentStatus.EXECUTING).new_status
        incident.status = cur.value

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="plan_proposed",
        actor=created_by,
        timestamp=now,
        note=f"Proposed remediation plan {pid} with {len(actions)} action(s) (approval_state={approval_state}).",
        payload={"plan_id": pid, "incident_status": incident.status},
    )
    await session.commit()
    return await get_plan_or_404(session, pid)


async def decide_plan_approval(
    session: AsyncSession,
    *,
    incident_id: str,
    decision: RemediationPlanApproval,
    plan_id: str | None = None,
) -> RemediationPlan:
    """Approve, reject, or escalate a remediation plan and update incident status."""
    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)

    if plan_id is not None:
        plan = await get_plan_or_404(session, plan_id)
    else:
        plans = await list_incident_plans(session, incident_id)
        if not plans:
            raise NotFoundError("RemediationPlan for incident", incident_id)
        plan = plans[0]

    plan.approval_state = decision.decision
    plan.approved_by = decision.actor
    plan.approved_role = decision.role
    plan.approval_rationale = decision.rationale
    plan.approved_at = now

    # Section 20 Human Checkpoint: if operator edited the plan before approving, record OperatorCorrection.
    edited = False
    if decision.edited_ladder_level is not None or decision.edited_params is not None:
        target_act = (
            next((a for a in plan.actions if a.id == decision.edited_action_id), None)
            if decision.edited_action_id
            else (plan.actions[0] if plan.actions else None)
        )
        if target_act is not None:
            orig_snapshot = {
                "action_id": target_act.id,
                "ladder_level": target_act.ladder_level,
                "params": dict(target_act.params),
            }
            if decision.edited_ladder_level is not None:
                target_act.ladder_level = decision.edited_ladder_level.value
            if decision.edited_params is not None:
                target_act.params = dict(decision.edited_params)
            edited = True
            session.add(
                OperatorCorrection(
                    incident_id=incident.id,
                    correction_type="plan",
                    original_value=orig_snapshot,
                    corrected_value={
                        "action_id": target_act.id,
                        "ladder_level": target_act.ladder_level,
                        "params": dict(target_act.params),
                    },
                    rationale=decision.rationale,
                    actor=decision.actor,
                )
            )

    cur = IncidentStatus(incident.status)
    if cur == IncidentStatus.AWAITING_APPROVAL:
        if decision.decision == "approved":
            incident.status = validate_transition(cur, IncidentStatus.EXECUTING).new_status.value
        elif decision.decision == "rejected":
            incident.status = validate_transition(cur, IncidentStatus.NEEDS_REVIEW).new_status.value
        elif decision.decision == "escalated":
            incident.status = validate_transition(cur, IncidentStatus.ESCALATED).new_status.value

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="plan_edited_and_approved" if edited else f"plan_{decision.decision}",
        actor=decision.actor,
        actor_role=decision.role,
        timestamp=now,
        note=decision.rationale,
        payload={"plan_id": plan.id, "incident_status": incident.status, "edited": edited},
    )
    await session.commit()
    return await get_plan_or_404(session, plan.id)


async def execute_remediation_action(
    session: AsyncSession,
    *,
    incident_id: str,
    plan_id: str,
    action_id: str,
    target: str,
    actor: str,
    idempotency_key: str,
    dry_run: bool = False,
    is_direct_patch: bool = False,
    simulate_saga_failure: bool = False,
    now_override: datetime | None = None,
    remediation_adapter: Remediation | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute an action through idempotency cache, Safety Chain, and GitOps Saga + Outbox."""
    now = now_override or datetime.now(UTC)
    audit = PostgresAuditStore(session)

    # 1. Idempotency check (R5, R11): duplicate key returns 200 + action_replayed=True without re-executing.
    existing_key = await session.get(IdempotencyKey, idempotency_key)
    if existing_key is not None:
        existing_key.replay_count += 1
        replay_body = dict(existing_key.response_body)
        replay_body["action_replayed"] = True
        replay_body["replay_count"] = existing_key.replay_count
        await audit.append_event(
            entity_id=incident_id,
            event_type="action_replayed",
            actor=actor,
            timestamp=now,
            note=f"Idempotent replay #{existing_key.replay_count} for key '{idempotency_key}'.",
            payload={"action_id": existing_key.action_id, "idempotency_key": idempotency_key},
        )
        await session.commit()
        return 200, replay_body

    incident = await get_incident_or_404(session, incident_id)
    plan = await get_plan_or_404(session, plan_id)
    action = next((a for a in plan.actions if a.id == action_id), None)
    if action is None:
        raise NotFoundError("RemediationAction", action_id)

    # 2. Gather live safety context (kill switch, mesh object self-heal, recent human/emergency change).
    ks = await session.get(SystemControl, "global_kill_switch")
    kill_switch_enabled = bool(ks is not None and ks.is_enabled)

    mesh_id = action.target_mesh_object_id or target
    mesh_obj = await session.get(MeshObject, mesh_id)
    self_heal_enabled = bool(mesh_obj is not None and mesh_obj.self_heal_enabled)

    causal_emergency = False
    recent_human_author: str | None = None
    recent_human_at: datetime | None = None

    top_attr = incident.attributions[0] if incident.attributions else None
    if top_attr and top_attr.change_event_id:
        ce = await session.get(ChangeEvent, top_attr.change_event_id)
        if ce is not None:
            causal_emergency = bool(ce.is_emergency)
            if ce.actor_type == "human":
                recent_human_author = ce.author
                recent_human_at = ce.committed_at

    # 3. Run Chain of Responsibility Safety Chain.
    safety_ctx = SafetyContext(
        incident_status=incident.status,
        autonomy_level=AutonomyLevel(incident.autonomy_level),
        ladder_level=LadderLevel(action.ladder_level),
        idempotency_class=IdempotencyClass(action.idempotency_class),
        requires_approval=bool(action.requires_approval),
        approval_state=plan.approval_state,
        approved_role=plan.approved_role,
        kill_switch_enabled=kill_switch_enabled,
        now_utc=now,
        target_self_heal_enabled=self_heal_enabled,
        is_direct_patch=is_direct_patch,
        causal_change_is_emergency=causal_emergency,
        recent_human_author=recent_human_author,
        recent_human_changed_at=recent_human_at,
        human_cooldown=timedelta(minutes=30),
    )
    decision = run_safety_chain(safety_ctx)
    if not decision.allowed:
        action.execution_state = "refused"
        action.refused_by_guard = decision.refused_by_guard
        action.refusal_reason = decision.detail or decision.message
        await audit.append_event(
            entity_id=incident.id,
            event_type="action_refused",
            actor=actor,
            timestamp=now,
            note=f"Refused by {decision.refused_by_guard}: {decision.error_code}",
            payload={"action_id": action.id, "error_code": decision.error_code},
        )
        await session.commit()
        if decision.error_code == "APPROVAL_REQUIRED":
            raise ApprovalRequiredError(
                approver_role="sre-lead"
                if action.idempotency_class == IdempotencyClass.IRREVERSIBLE.value
                else "sre-oncall",
                current_status=incident.status,
            )
        if decision.error_code == "RECENT_HUMAN_CHANGE":
            raise RecentHumanChangeError(
                author=recent_human_author or "unknown",
                changed_at=recent_human_at.isoformat() if recent_human_at else "unknown",
                current_status=incident.status,
            )
        raise ConflictError(
            code=decision.error_code or "SAFETY_GUARD_REFUSED",
            message=decision.message or "Action refused by safety guard.",
            detail=decision.detail or "Action refused.",
        )

    # 4. Execute GitOps Saga + Transactional Outbox.
    outbox_id = uuid.uuid4()
    if simulate_saga_failure:
        action.execution_state = "compensated"
        action.executed_at = now
        action.outcome = {
            "saga_status": "compensated",
            "reason": "Simulated mid-saga GitOps push failure; compensation applied cleanly.",
            "target": target,
        }
        session.add(
            OutboxEvent(
                id=outbox_id,
                aggregate_id=incident.id,
                topic="gitops.compensation",
                payload={"action_id": action.id, "target": target, "actor": actor},
                status="pending",
            )
        )
        cur = IncidentStatus(incident.status)
        if cur == IncidentStatus.EXECUTING:
            incident.status = validate_transition(cur, IncidentStatus.ESCALATED).new_status.value
    else:
        adapter = remediation_adapter or build_remediation_adapter(get_settings())
        exec_params: dict[str, Any] = {
            **dict(action.params or {}),
            "incident_id": incident.id,
            "dry_run": dry_run,
        }
        if mesh_obj is not None:
            git_repo = getattr(mesh_obj, "git_repo", None)
            git_path = getattr(mesh_obj, "git_path", None)
            if git_repo:
                exec_params.setdefault("git_repo", git_repo)
            if git_path:
                exec_params.setdefault("git_path", git_path)
        if top_attr is not None:
            if top_attr.field is not None:
                exec_params.setdefault("field", top_attr.field)
            if top_attr.previous_value is not None:
                exec_params.setdefault("previous_value", top_attr.previous_value)
            if top_attr.current_value is not None:
                exec_params.setdefault("current_value", top_attr.current_value)

        adapter_outcome = await adapter.execute(
            action=action.ladder_level,
            target=target,
            idempotency_key=idempotency_key,
            params=exec_params,
        )
        action.execution_state = "executed"
        action.executed_at = now
        action.outcome = {
            **adapter_outcome,
            "outbox_event_id": str(outbox_id),
        }
        session.add(
            OutboxEvent(
                id=outbox_id,
                aggregate_id=incident.id,
                topic="gitops.remediation",
                payload={
                    "incident_id": incident.id,
                    "plan_id": plan.id,
                    "action_id": action.id,
                    "ladder_level": action.ladder_level,
                    "target": target,
                    "dry_run": dry_run,
                    "params": action.params,
                },
                status="pending",
            )
        )
        cur = IncidentStatus(incident.status)
        if cur == IncidentStatus.EXECUTING:
            incident.status = validate_transition(cur, IncidentStatus.VERIFYING).new_status.value

    response_body: dict[str, Any] = {
        "incident_id": incident.id,
        "incident_status": incident.status,
        "plan_id": plan.id,
        "action_id": action.id,
        "execution_state": action.execution_state,
        "outcome": action.outcome,
        "outbox_event_id": str(outbox_id),
        "action_replayed": False,
        "replay_count": 0,
    }
    session.add(
        IdempotencyKey(
            key=idempotency_key,
            action_id=action.id,
            response_status=201,
            response_body=response_body,
            replay_count=0,
        )
    )
    await audit.append_event(
        entity_id=incident.id,
        event_type="action_compensated" if simulate_saga_failure else "action_executed",
        actor=actor,
        timestamp=now,
        note=f"Action {action.id} ({action.ladder_level}) on {target} -> {action.execution_state}.",
        payload={"action_id": action.id, "outbox_event_id": str(outbox_id)},
    )
    await session.commit()
    return 201, response_body


async def record_recovery_verification(
    session: AsyncSession,
    *,
    incident_id: str,
    cause_removed: bool,
    symptom_resolved: bool,
    actor: str,
    note: str,
    post_sli: float | None = None,
    return_to_planning: bool = False,
) -> dict[str, Any]:
    """Record independent cause_removed and symptom_resolved verification (R6, R12)."""
    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)

    slo_stmt = select(SloConfig).where(SloConfig.service_id == incident.service_id)
    slo = (await session.execute(slo_stmt)).scalar_one_or_none()
    objective = float(slo.objective) if slo is not None else None

    verdict = evaluate_recovery_verification(
        cause_removed=cause_removed,
        symptom_resolved=symptom_resolved,
        post_sli=post_sli,
        objective=objective,
    )
    if verdict.cause_removed and incident.cause_removed_at is None:
        incident.cause_removed_at = now
    if verdict.symptom_resolved and incident.symptom_resolved_at is None:
        incident.symptom_resolved_at = now

    if return_to_planning and not verdict.fully_verified:
        tr = validate_transition(
            IncidentStatus(incident.status),
            IncidentStatus.PLANNING,
            reason=note,
        )
        incident.status = tr.new_status.value

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="recovery_verified" if verdict.fully_verified else "verification_partial",
        actor=actor,
        timestamp=now,
        note=f"{verdict.summary} ({note})",
        payload={
            "cause_removed": verdict.cause_removed,
            "symptom_resolved": verdict.symptom_resolved,
            "fully_verified": verdict.fully_verified,
            "post_sli": post_sli,
        },
    )
    await session.commit()
    refreshed = await get_incident_or_404(session, incident_id)
    return {
        "incident": refreshed,
        "cause_removed": verdict.cause_removed,
        "symptom_resolved": verdict.symptom_resolved,
        "fully_verified": verdict.fully_verified,
        "summary": verdict.summary,
    }


async def close_incident_human_only(
    session: AsyncSession,
    *,
    incident_id: str,
    actor: str,
    actor_type: str,
    note: str,
    error_budget_consumed: Decimal | None = None,
) -> Incident:
    """Human-only closure requiring both cause_removed and symptom_resolved verification (R6)."""
    if actor_type.strip().lower() != "human":
        raise ForbiddenError("incident_closure (human-only)", "human")

    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)

    recovery_verified = (
        incident.cause_removed_at is not None and incident.symptom_resolved_at is not None
    )
    tr = validate_transition(
        IncidentStatus(incident.status),
        IncidentStatus.RESOLVED,
        recovery_verified=recovery_verified,
        closure_recorded=True,
    )
    incident.status = tr.new_status.value
    incident.closed_at = now
    incident.closed_by = actor
    if error_budget_consumed is not None:
        incident.error_budget_consumed = error_budget_consumed

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="incident_closed",
        actor=actor,
        timestamp=now,
        note=note,
        payload={
            "closed_by": actor,
            "error_budget_consumed": str(incident.error_budget_consumed),
        },
    )
    await session.commit()
    return await get_incident_or_404(session, incident_id)
