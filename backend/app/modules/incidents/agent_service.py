"""Bounded agent orchestration & trajectory persistence service (R15, R16)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.agent import AgentBudget, AgentRunResult, run_bounded_agent_loop
from app.domain.models import AutonomyLevel
from app.integrations.reasoning.adapters import FaultMode, build_reasoning_adapter
from app.integrations.remediation.adapters import build_remediation_adapter
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.modules.incidents.service import get_incident_or_404
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import AgentTrajectory, SystemControl


async def _is_kill_switch_enabled(session: AsyncSession) -> bool:
    ctrl = await session.get(SystemControl, "global_kill_switch")
    return bool(ctrl is not None and ctrl.is_enabled)


async def list_incident_trajectory(
    session: AsyncSession,
    incident_id: str,
) -> list[AgentTrajectory]:
    """Return all recorded agent trajectory steps for an incident in step order."""
    await get_incident_or_404(session, incident_id)
    stmt = (
        select(AgentTrajectory)
        .where(AgentTrajectory.incident_id == incident_id)
        .order_by(AgentTrajectory.step_number.asc(), AgentTrajectory.created_at.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def run_incident_agent(
    session: AsyncSession,
    settings: Settings,
    *,
    incident_id: str,
    scenario_id: str | None = None,
    reasoning_override: str | None = None,
    fault_mode: FaultMode = "malformed_json",
    approval_granted: bool = False,
    max_steps: int = 6,
    max_tokens: int = 8_000,
    max_duration_ms: int = 15_000,
    actor: str = "cha-bagan-agent",
) -> dict[str, Any]:
    """Run the bounded, guardrailed agent loop for an incident and persist its trajectory."""
    incident = await get_incident_or_404(session, incident_id)
    kill_switch = await _is_kill_switch_enabled(session)
    autonomy = AutonomyLevel(incident.autonomy_level)

    # Gather grounded evidence references & untrusted telemetry strings.
    evidence_refs: set[str] = set()
    untrusted_texts: dict[str, str] = {"incident.summary": incident.summary}
    top_attr = incident.attributions[0] if incident.attributions else None
    for attr in incident.attributions:
        if attr.change_event_id:
            evidence_refs.add(attr.change_event_id)
        if attr.mesh_object_id:
            evidence_refs.add(attr.mesh_object_id)
        untrusted_texts[f"attribution.{attr.rank}.rationale"] = attr.rationale
        for ev in attr.evidence:
            evidence_refs.add(ev.evidence_ref_id)
            untrusted_texts[f"evidence.{ev.evidence_ref_id}"] = ev.summary

    if scenario_id:
        adapter = FixtureTelemetryAdapter.from_scenario(scenario_id, Path(settings.FIXTURES_DIR))
        now = datetime.now(UTC)
        w_start = adapter.window_start or (now - timedelta(days=3))
        w_end = adapter.window_end or now
        logs = await adapter.query_logs("*", w_start, w_end)
        changes = await adapter.list_changes(None, w_start - timedelta(hours=24), w_end + timedelta(hours=1))
        for line in logs:
            evidence_refs.add(line.id)
            untrusted_texts[f"log.{line.id}"] = line.message
        for rev in changes:
            evidence_refs.add(rev.id)
            untrusted_texts[f"change.{rev.id}.message"] = rev.message

    context = {
        "incident_id": incident.id,
        "service_id": incident.service_id,
        "status": incident.status,
        "severity": incident.severity,
        "failure_mode": top_attr.failure_mode if top_attr else "unknown",
        "abstained": incident.status == "NEEDS_REVIEW",
        "top_change": top_attr.mesh_object_id or top_attr.change_event_id if top_attr else None,
        "evidence_refs": sorted(evidence_refs),
    }

    reasoning = build_reasoning_adapter(
        settings, override=reasoning_override, fault_mode=fault_mode
    )

    remediation = build_remediation_adapter(settings)

    async def _tool_executor(tool_name: str, tool_args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "propose_remediation_plan":
            return {
                "status": "proposed",
                "incident_id": incident.id,
                "action": tool_args.get("action", "roll_back"),
                "target": tool_args.get("target"),
            }
        if tool_name == "execute_remediation":
            target = str(tool_args.get("target") or (top_attr.mesh_object_id if top_attr else ""))
            exec_params = {
                **tool_args,
                "incident_id": incident.id,
            }
            if top_attr is not None:
                if top_attr.field is not None:
                    exec_params.setdefault("field", top_attr.field)
                if top_attr.previous_value is not None:
                    exec_params.setdefault("previous_value", top_attr.previous_value)
                if top_attr.current_value is not None:
                    exec_params.setdefault("current_value", top_attr.current_value)
            return await remediation.execute(
                action=str(tool_args.get("action", "roll_back")),
                target=target,
                idempotency_key=f"agent-{incident.id}-{target}",
                params=exec_params,
            )
        return {"status": "ok", "tool": tool_name, "args": tool_args}

    run_result: AgentRunResult = await run_bounded_agent_loop(
        incident_id=incident.id,
        context=context,
        untrusted_texts=untrusted_texts,
        known_evidence_refs=evidence_refs,
        reasoning=reasoning,
        tool_executor=_tool_executor,
        autonomy_level=autonomy,
        kill_switch_enabled=kill_switch,
        approval_granted=approval_granted,
        budget=AgentBudget(
            max_steps=max_steps,
            max_tokens=max_tokens,
            max_duration_ms=max_duration_ms,
        ),
    )

    # Persist every trajectory step in Postgres.
    existing_steps = await list_incident_trajectory(session, incident.id)
    step_offset = max((s.step_number for s in existing_steps), default=0)

    persisted_rows: list[AgentTrajectory] = []
    for step in run_result.steps:
        row = AgentTrajectory(
            incident_id=incident.id,
            step_number=step_offset + step.step_number,
            agent_role=step.agent_role,
            input_digest=step.input_digest,
            reasoning_summary=step.reasoning_summary,
            tool_name=step.tool_name,
            tool_args=step.tool_args,
            tool_result=step.tool_result,
            guardrail_decision=step.guardrail_decision,
            guardrail_detail=step.guardrail_detail,
            duration_ms=step.duration_ms,
            tokens_used=step.tokens_used,
        )
        session.add(row)
        persisted_rows.append(row)

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="agent_run_completed",
        actor=actor,
        timestamp=datetime.now(UTC),
        note=(
            f"Agent loop completed={run_result.completed} "
            f"(autonomy={autonomy.value}, kill_switch={kill_switch}, "
            f"injections={len(run_result.injection_findings)})"
        ),
        payload={
            "halted_reason": run_result.halted_reason,
            "total_tokens": run_result.total_tokens,
            "steps_recorded": len(persisted_rows),
        },
    )
    await session.commit()

    return {
        "result": asdict(run_result),
        "trajectory_steps_recorded": len(persisted_rows),
    }
