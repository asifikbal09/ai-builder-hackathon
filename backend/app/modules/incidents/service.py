"""Incidents orchestration service: Observe -> Correlate -> Attribute -> Blast Radius (R2, R3, R9, R10)."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions.errors import NotFoundError
from app.domain.attribute import AttributionOutcome, attribute_incident
from app.domain.burn_rate import (
    BudgetingMethod,
    WindowAssumption,
    bucket_observations_by_minute,
    evaluate_burn_rate,
)
from app.domain.correlate import CorrelationResult, correlate_telemetry
from app.domain.learn import CorrectionRecord, match_operator_correction_hints
from app.domain.lifecycle import validate_transition
from app.domain.models import ConfigRevision, IncidentStatus
from app.domain.observe import (
    ExclusionPolicy,
    evaluate_latency_sli,
    evaluate_sli_from_requests,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.modules.catalog.models import ChangeEvent, MeshObject, Service
from app.modules.incidents.models import (
    AttributionEvidence,
    Incident,
    IncidentAttribution,
    IncidentBlastRadius,
)
from app.modules.incidents.schemas import AttributionDecisionRequest, IncidentPatch
from app.modules.observe.service import get_slo_config_or_404, slo_burn_tiers
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import OperatorCorrection


async def _load_mesh_object_map(session: AsyncSession) -> dict[str, str]:
    rows = (await session.execute(select(MeshObject.id, MeshObject.service_id))).all()
    return {obj_id: svc_id for obj_id, svc_id in rows}


async def _upsert_change_events(
    session: AsyncSession,
    revisions: list[ConfigRevision],
    known_mesh_ids: set[str],
) -> None:
    valid_sources = {"git", "gitops", "k8s_audit", "feature_flag"}
    valid_actors = {"human", "merger", "bot", "service_account"}
    for rev in revisions:
        if await session.get(ChangeEvent, rev.id) is not None:
            continue
        fq_id = f"{rev.object_kind}/{rev.object_name}"
        mesh_id = fq_id if fq_id in known_mesh_ids else None
        session.add(
            ChangeEvent(
                id=rev.id,
                source_type=rev.source_type if rev.source_type in valid_sources else "git",
                mesh_object_id=mesh_id,
                raw_target_ref=fq_id,
                field=rev.field,
                previous_value=rev.previous_value,
                current_value=rev.current_value,
                commit_sha=rev.commit_sha or None,
                author=rev.author,
                actor_type=rev.actor_type if rev.actor_type in valid_actors else "human",
                committed_at=rev.committed_at,
                merged_at=rev.merged_at,
                synced_at=rev.synced_at,
                message=rev.message,
                is_emergency=rev.is_emergency,
            )
        )
    await session.flush()


async def analyze_and_persist_incident(
    session: AsyncSession,
    adapter: FixtureTelemetryAdapter,
    *,
    service_id: str,
    incident_id: str | None = None,
    window_assumption: WindowAssumption = "observed_only",
    actor: str = "cha-bagan-correlator",
) -> dict[str, Any]:
    """Run Observe + Correlate + Attribute + Blast Radius and persist an Incident with audit trail."""
    service = await session.get(Service, service_id)
    if service is None:
        raise NotFoundError("Service", service_id)

    slo = await get_slo_config_or_404(session, service_id)
    mesh_map = await _load_mesh_object_map(session)
    known_mesh_ids = set(mesh_map)
    known_services = set((await session.execute(select(Service.id))).scalars().all())

    now = datetime.now(UTC)
    window_start = adapter.window_start or (now - timedelta(days=3))
    window_end = adapter.window_end or now

    # Query telemetry across all involved services (metrics/logs/traces use '*' so downstream spans/metrics join).
    requests = await adapter.query_requests(service_id, window_start, window_end)
    all_metrics = await adapter.query_metrics("*", window_start, window_end)
    all_logs = await adapter.query_logs("*", window_start, window_end)
    all_traces = await adapter.query_traces("*", window_start, window_end)
    changes = await adapter.list_changes(None, window_start - timedelta(hours=24), window_end + timedelta(hours=1))

    policy = ExclusionPolicy(
        exclude_canary=bool(slo.exclude_canary),
        exclude_mesh_rejected=bool(slo.exclude_mesh_rejected),
        exclude_retries=bool(slo.exclude_retries),
    )
    low_traffic_min = int(slo.low_traffic_min_requests)
    objective = float(slo.objective)
    window_days = int(slo.window_days)
    budgeting_method: BudgetingMethod = (
        "timeslices" if slo.budgeting_method == "timeslices" else "occurrences"
    )
    tiers = slo_burn_tiers(slo)

    sli = evaluate_sli_from_requests(requests, policy, low_traffic_min_requests=low_traffic_min)
    latency_sli = evaluate_latency_sli(
        requests,
        policy,
        threshold_ms=float(slo.latency_p99_threshold_ms or 500),
        low_traffic_min_requests=low_traffic_min,
    )
    minute_buckets = bucket_observations_by_minute(requests, policy)
    burn_rate = evaluate_burn_rate(
        minute_buckets,
        objective=objective,
        window_days=window_days,
        tiers=tiers,
        budgeting_method=budgeting_method,
        window_assumption=window_assumption,
        low_traffic_min_requests=low_traffic_min,
    )

    correlation: CorrelationResult = correlate_telemetry(
        service_id=service_id,
        metrics=all_metrics,
        logs=all_logs,
        traces=all_traces,
        latency_breached=latency_sli.breached,
    )
    outcome: AttributionOutcome = attribute_incident(
        service_id=service_id,
        is_edge_path=bool(service.is_edge_path),
        window_start=window_start,
        window_end=window_end,
        correlation=correlation,
        changes=changes,
        requests=requests,
        policy=policy,
        sli=sli,
        latency_sli=latency_sli,
        burn_rate=burn_rate,
        logs=all_logs,
        traces=all_traces,
        mesh_object_service_map=mesh_map,
    )

    await _upsert_change_events(session, changes, known_mesh_ids)

    # Enforce Section 9 lifecycle transitions: DETECTED -> ATTRIBUTING -> ATTRIBUTED / NEEDS_REVIEW.
    t1 = validate_transition(IncidentStatus.DETECTED, IncidentStatus.ATTRIBUTING)
    t2 = validate_transition(t1.new_status, outcome.recommended_status)

    inc_id = incident_id or f"INC-{(adapter.scenario_id or 'LIVE').upper()}-{uuid.uuid4().hex[:8]}"
    top_candidate = outcome.candidates[0] if outcome.candidates else None
    summary = (
        f"[{adapter.scenario_id or 'LIVE'}] {service_id}: {outcome.failure_mode}"
        + (
            f" -> {top_candidate.mesh_object_id} ({top_candidate.field})"
            if top_candidate and not outcome.abstained and top_candidate.mesh_object_id
            else " (NEEDS_REVIEW)"
        )
    )

    incident = Incident(
        id=inc_id,
        service_id=service_id,
        summary=summary,
        status=t2.new_status.value,
        processing_state="idle",
        severity=outcome.severity.value,
        severity_reason=outcome.severity_reason,
        autonomy_level="L2",
        error_budget_consumed=Decimal(str(round(burn_rate.error_budget_consumed_ratio, 6))),
        retry_amplification_factor=(
            Decimal(str(round(sli.retry_amplification, 3)))
            if sli.retry_amplification is not None
            else None
        ),
        internal_error_rate=(
            Decimal(str(round(sli.internal_error_rate, 6)))
            if sli.internal_error_rate is not None
            else None
        ),
        user_visible_error_rate=(
            Decimal(str(round(sli.error_rate, 6)))
            if sli.error_rate is not None
            else None
        ),
    )
    session.add(incident)
    await session.flush()

    for cand in outcome.candidates:
        attr_row = IncidentAttribution(
            incident_id=inc_id,
            mesh_object_id=cand.mesh_object_id if cand.mesh_object_id in known_mesh_ids else None,
            change_event_id=cand.change_event_id,
            field=cand.field,
            previous_value=cand.previous_value,
            current_value=cand.current_value,
            failure_mode=cand.failure_mode,
            rank=cand.rank,
            status=cand.status,
            rationale=cand.rationale,
            actor=actor,
        )
        attr_row.evidence = [
            AttributionEvidence(
                evidence_type=ev.evidence_type,
                evidence_ref_id=ev.evidence_ref_id[:128],
                query_expr=ev.query_expr,
                summary=ev.summary,
            )
            for ev in cand.evidence
        ]
        session.add(attr_row)

    for br in outcome.blast_radius:
        br_svc = br.service_id if br.service_id in known_services else service_id
        session.add(
            IncidentBlastRadius(
                incident_id=inc_id,
                service_id=br_svc,
                route=br.route,
                pod_name=br.pod_name,
                merchant_id=br.merchant_id,
                user_visible_requests=br.user_visible_requests,
                user_visible_error_rate=Decimal(str(round(br.user_visible_error_rate, 6))),
            )
        )

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=inc_id,
        event_type="incident_detected",
        actor=actor,
        timestamp=now,
        note=f"Detected incident on {service_id} (scenario={adapter.scenario_id}).",
        payload={"scenario_id": adapter.scenario_id, "sli": sli.sli, "burn_tier": burn_rate.highest_firing_tier},
    )
    await audit.append_event(
        entity_id=inc_id,
        event_type="state_transition",
        actor=actor,
        timestamp=now,
        note=f"{t1.previous_status.value} -> {t1.new_status.value} -> {t2.new_status.value}",
        payload={
            "failure_mode": outcome.failure_mode,
            "abstained": outcome.abstained,
            "abstention_reason": outcome.abstention_reason,
            "severity": outcome.severity.value,
        },
    )

    await session.commit()

    # Surface matching prior operator corrections for this service / failure mode (R14 reuse).
    corr_rows = list(
        (
            await session.execute(
                select(OperatorCorrection).order_by(OperatorCorrection.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    prior_hints: list[dict[str, Any]] = []
    if corr_rows:
        corr_inc_ids = {c.incident_id for c in corr_rows}
        svc_pairs = (
            await session.execute(
                select(Incident.id, Incident.service_id).where(Incident.id.in_(corr_inc_ids))
            )
        ).all()
        svc_by_inc = {iid: sid for iid, sid in svc_pairs}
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
        matched = match_operator_correction_hints(
            records,
            service_id=service_id,
            failure_mode=outcome.failure_mode,
            mesh_object_id=top_candidate.mesh_object_id if top_candidate else None,
        )
        prior_hints = [asdict(h) for h in matched]

    persisted = await get_incident_or_404(session, inc_id)
    return {
        "incident": persisted,
        "correlation": asdict(correlation),
        "attribution": asdict(outcome),
        "prior_correction_hints": prior_hints,
    }


async def get_incident_or_404(session: AsyncSession, incident_id: str) -> Incident:
    stmt = (
        select(Incident)
        .options(
            selectinload(Incident.attributions).selectinload(IncidentAttribution.evidence),
            selectinload(Incident.blast_radius),
        )
        .where(Incident.id == incident_id)
    )
    incident = (await session.execute(stmt)).scalar_one_or_none()
    if incident is None:
        raise NotFoundError("Incident", incident_id)
    return incident


async def list_incidents(
    session: AsyncSession,
    *,
    status: str | None = None,
    severity: str | None = None,
    service_id: str | None = None,
) -> list[Incident]:
    stmt = (
        select(Incident)
        .options(
            selectinload(Incident.attributions).selectinload(IncidentAttribution.evidence),
            selectinload(Incident.blast_radius),
        )
        .order_by(Incident.created_at.desc())
    )
    if status:
        stmt = stmt.where(Incident.status == status)
    if severity:
        stmt = stmt.where(Incident.severity == severity)
    if service_id:
        stmt = stmt.where(Incident.service_id == service_id)
    return list((await session.execute(stmt)).scalars().all())


async def patch_incident(
    session: AsyncSession,
    incident_id: str,
    payload: IncidentPatch,
) -> Incident:
    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)
    changes: dict[str, Any] = {}

    if payload.status is not None and payload.status.value != incident.status:
        tr = validate_transition(
            IncidentStatus(incident.status),
            payload.status,
            reason=payload.reason,
        )
        changes["status"] = {"from": tr.previous_status.value, "to": tr.new_status.value}
        incident.status = tr.new_status.value

    if payload.severity is not None:
        changes["severity"] = {"from": incident.severity, "to": payload.severity.value}
        incident.severity = payload.severity.value
    if payload.severity_reason is not None:
        incident.severity_reason = payload.severity_reason
    if payload.autonomy_level is not None:
        changes["autonomy_level"] = {"from": incident.autonomy_level, "to": payload.autonomy_level.value}
        incident.autonomy_level = payload.autonomy_level.value

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type="incident_updated",
        actor=payload.actor,
        timestamp=now,
        note=payload.reason,
        payload=changes,
    )
    await session.commit()
    return await get_incident_or_404(session, incident_id)


async def decide_incident_attribution(
    session: AsyncSession,
    incident_id: str,
    payload: AttributionDecisionRequest,
) -> Incident:
    """Confirm, correct, or decline an incident's attribution with full audit & OperatorCorrection."""
    incident = await get_incident_or_404(session, incident_id)
    now = datetime.now(UTC)
    current_status = IncidentStatus(incident.status)

    target_attr: IncidentAttribution | None = None
    if payload.attribution_id is not None:
        target_attr = next((a for a in incident.attributions if a.id == payload.attribution_id), None)
        if target_attr is None:
            raise NotFoundError("IncidentAttribution", str(payload.attribution_id))
    elif incident.attributions:
        target_attr = incident.attributions[0]

    original_snapshot = (
        {
            "mesh_object_id": target_attr.mesh_object_id,
            "change_event_id": target_attr.change_event_id,
            "field": target_attr.field,
            "failure_mode": target_attr.failure_mode,
            "status": target_attr.status,
        }
        if target_attr is not None
        else {}
    )

    if payload.decision == "confirm":
        if target_attr is None:
            raise NotFoundError("IncidentAttribution for incident", incident_id)
        target_attr.status = "confirmed"
        if current_status == IncidentStatus.NEEDS_REVIEW:
            t1 = validate_transition(current_status, IncidentStatus.ATTRIBUTING)
            t2 = validate_transition(t1.new_status, IncidentStatus.ATTRIBUTED)
            incident.status = t2.new_status.value
    elif payload.decision == "decline":
        for attr in incident.attributions:
            if attr.status in ("proposed", "confirmed"):
                attr.status = "declined"
        if current_status != IncidentStatus.NEEDS_REVIEW:
            tr = validate_transition(
                current_status,
                IncidentStatus.NEEDS_REVIEW,
                reason=payload.rationale,
            )
            incident.status = tr.new_status.value
        session.add(
            OperatorCorrection(
                incident_id=incident.id,
                correction_type="attribution",
                original_value=original_snapshot,
                corrected_value={"decision": "declined", "status": "NEEDS_REVIEW"},
                rationale=payload.rationale,
                actor=payload.actor,
            )
        )
    elif payload.decision == "correct":
        mesh_map = await _load_mesh_object_map(session)
        for attr in incident.attributions:
            if attr.status in ("proposed", "confirmed"):
                attr.status = "ruled_out"
            attr.rank += 1

        new_mesh_id = payload.mesh_object_id if payload.mesh_object_id in mesh_map else None
        new_change_id: str | None = None
        if payload.change_event_id:
            existing_ce = await session.get(ChangeEvent, payload.change_event_id)
            if existing_ce is not None:
                new_change_id = payload.change_event_id
        new_failure_mode = payload.failure_mode or (
            target_attr.failure_mode if target_attr is not None else "unknown"
        )
        corrected_row = IncidentAttribution(
            incident_id=incident.id,
            mesh_object_id=new_mesh_id,
            change_event_id=new_change_id,
            field=payload.field,
            previous_value=payload.previous_value,
            current_value=payload.current_value,
            failure_mode=new_failure_mode,
            rank=1,
            status="corrected",
            rationale=payload.rationale,
            actor=payload.actor,
        )
        session.add(corrected_row)
        session.add(
            OperatorCorrection(
                incident_id=incident.id,
                correction_type="attribution",
                original_value=original_snapshot,
                corrected_value={
                    "mesh_object_id": payload.mesh_object_id,
                    "change_event_id": payload.change_event_id,
                    "field": payload.field,
                    "failure_mode": new_failure_mode,
                },
                rationale=payload.rationale,
                actor=payload.actor,
            )
        )
        if current_status == IncidentStatus.NEEDS_REVIEW:
            t1 = validate_transition(current_status, IncidentStatus.ATTRIBUTING)
            t2 = validate_transition(t1.new_status, IncidentStatus.ATTRIBUTED)
            incident.status = t2.new_status.value

    audit = PostgresAuditStore(session)
    await audit.append_event(
        entity_id=incident.id,
        event_type=f"attribution_{payload.decision}",
        actor=payload.actor,
        timestamp=now,
        note=payload.rationale,
        payload={
            "decision": payload.decision,
            "new_incident_status": incident.status,
            "mesh_object_id": payload.mesh_object_id,
            "change_event_id": payload.change_event_id,
        },
    )
    await session.commit()
    return await get_incident_or_404(session, incident_id)
