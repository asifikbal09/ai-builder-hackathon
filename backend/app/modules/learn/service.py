"""Learn stage orchestration service: Calibration, PIR export & operator correction reuse (R14)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domain.learn import (
    CorrectionRecord,
    IncidentSummaryRecord,
    PirDocument,
    PirTimelineEntry,
    build_pir_document,
    compute_calibration_metrics,
    match_operator_correction_hints,
    render_pir_markdown,
)
from app.modules.incidents.models import Incident, IncidentAttribution
from app.modules.incidents.service import get_incident_or_404
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import AgentTrajectory, OperatorCorrection
from app.modules.ops.schemas import OperatorCorrectionRead
from app.modules.remediation.service import list_incident_plans


async def _load_correction_records(session: AsyncSession) -> tuple[list[CorrectionRecord], list[OperatorCorrection]]:
    corr_rows = list(
        (
            await session.execute(
                select(OperatorCorrection).order_by(OperatorCorrection.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    inc_ids = {c.incident_id for c in corr_rows}
    svc_by_inc: dict[str, str] = {}
    if inc_ids:
        pairs = (
            await session.execute(select(Incident.id, Incident.service_id).where(Incident.id.in_(inc_ids)))
        ).all()
        svc_by_inc = {iid: sid for iid, sid in pairs}

    records = [
        CorrectionRecord(
            correction_id=str(c.id),
            incident_id=c.incident_id,
            service_id=svc_by_inc.get(c.incident_id, ""),
            correction_type=c.correction_type,
            original_value=dict(c.original_value),
            corrected_value=dict(c.corrected_value),
            rationale=c.rationale,
            actor=c.actor,
            created_at=c.created_at,
        )
        for c in corr_rows
    ]
    return records, corr_rows


async def get_calibration_report(session: AsyncSession) -> dict[str, Any]:
    """Compute live calibration metrics and return the operator correction ledger."""
    inc_rows = list(
        (
            await session.execute(
                select(Incident).options(selectinload(Incident.attributions))
            )
        )
        .scalars()
        .all()
    )
    summaries = [
        IncidentSummaryRecord(
            incident_id=inc.id,
            service_id=inc.service_id,
            status=inc.status,
            severity=inc.severity,
            top_attribution_status=inc.attributions[0].status if inc.attributions else None,
            top_failure_mode=inc.attributions[0].failure_mode if inc.attributions else None,
        )
        for inc in inc_rows
    ]

    guardrail_decisions = list(
        (await session.execute(select(AgentTrajectory.guardrail_decision))).scalars().all()
    )
    _records, corr_rows = await _load_correction_records(session)

    report = compute_calibration_metrics(
        incidents=summaries,
        guardrail_decisions=guardrail_decisions,
        total_corrections=len(corr_rows),
    )
    return {
        "calibration": asdict(report),
        "operator_corrections": [
            OperatorCorrectionRead.model_validate(c).model_dump(mode="json") for c in corr_rows[:50]
        ],
    }


async def get_correction_hints(
    session: AsyncSession,
    *,
    service_id: str,
    failure_mode: str | None = None,
    mesh_object_id: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    records, _rows = await _load_correction_records(session)
    hints = match_operator_correction_hints(
        records,
        service_id=service_id,
        failure_mode=failure_mode,
        mesh_object_id=mesh_object_id,
        limit=limit,
    )
    return [asdict(h) for h in hints]


async def generate_incident_pir(
    session: AsyncSession,
    incident_id: str,
) -> tuple[PirDocument, str]:
    """Assemble a complete JSON + Markdown Post-Incident Review for an incident."""
    incident = await get_incident_or_404(session, incident_id)
    plans = await list_incident_plans(session, incident_id)
    audit = PostgresAuditStore(session)
    history = await audit.list_events(incident_id)

    traj_rows = list(
        (
            await session.execute(
                select(AgentTrajectory)
                .where(AgentTrajectory.incident_id == incident_id)
                .order_by(AgentTrajectory.step_number.asc())
            )
        )
        .scalars()
        .all()
    )
    corr_rows = list(
        (
            await session.execute(
                select(OperatorCorrection)
                .where(OperatorCorrection.incident_id == incident_id)
                .order_by(OperatorCorrection.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    top_attr: IncidentAttribution | None = incident.attributions[0] if incident.attributions else None
    root_cause = (
        {
            "failure_mode": top_attr.failure_mode,
            "mesh_object_id": top_attr.mesh_object_id,
            "change_event_id": top_attr.change_event_id,
            "field": top_attr.field,
            "previous_value": top_attr.previous_value,
            "current_value": top_attr.current_value,
            "status": top_attr.status,
            "rationale": top_attr.rationale,
        }
        if top_attr is not None
        else None
    )
    evidence_count = sum(len(a.evidence) for a in incident.attributions)

    blast_radius = [
        {
            "service_id": b.service_id,
            "route": b.route,
            "pod_name": b.pod_name,
            "merchant_id": b.merchant_id,
            "user_visible_requests": b.user_visible_requests,
            "user_visible_error_rate": float(b.user_visible_error_rate),
        }
        for b in incident.blast_radius
    ]
    remediation_actions = [
        {
            "id": act.id,
            "plan_id": plan.id,
            "ladder_level": act.ladder_level,
            "target_mesh_object_id": act.target_mesh_object_id,
            "execution_state": act.execution_state,
            "refused_by_guard": act.refused_by_guard,
        }
        for plan in plans
        for act in plan.actions
    ]
    guardrail_events = [
        {
            "step_number": t.step_number,
            "agent_role": t.agent_role,
            "guardrail_decision": t.guardrail_decision,
            "guardrail_detail": t.guardrail_detail,
            "tool_name": t.tool_name,
        }
        for t in traj_rows
        if t.guardrail_decision != "allow"
    ]
    corrections = [
        {
            "id": str(c.id),
            "correction_type": c.correction_type,
            "original_value": c.original_value,
            "corrected_value": c.corrected_value,
            "rationale": c.rationale,
            "actor": c.actor,
        }
        for c in corr_rows
    ]
    timeline = [
        PirTimelineEntry(
            occurred_at=ev.occurred_at.isoformat(),
            event_type=ev.event_type,
            actor=ev.actor,
            note=ev.note,
        )
        for ev in history
    ]

    pir = build_pir_document(
        incident_id=incident.id,
        service_id=incident.service_id,
        status=incident.status,
        severity=incident.severity,
        severity_reason=incident.severity_reason,
        summary=incident.summary,
        error_budget_consumed=float(incident.error_budget_consumed),
        cause_removed_at=incident.cause_removed_at,
        symptom_resolved_at=incident.symptom_resolved_at,
        closed_at=incident.closed_at,
        closed_by=incident.closed_by,
        root_cause=root_cause,
        evidence_count=evidence_count,
        blast_radius=blast_radius,
        remediation_actions=remediation_actions,
        guardrail_events=guardrail_events,
        operator_corrections=corrections,
        timeline=timeline,
    )
    return pir, render_pir_markdown(pir)
