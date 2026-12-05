from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.core.config import Settings, get_settings
from app.core.exceptions.errors import NotFoundError
from app.core.observability import evaluate_platform_self_alerts, platform_metrics
from app.db.session import SessionDep
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import AgentTrajectory, HistoryEvent, OutboxEvent, SystemControl
from app.modules.ops.outbox_worker import dispatch_pending_outbox_events, list_outbox_events
from app.modules.ops.schemas import (
    HistoryEventRead,
    OutboxEventRead,
    SystemControlRead,
    SystemControlUpdate,
)

router = APIRouter(tags=["ops"])


@router.get("/history/{entity_id}", response_model=list[HistoryEventRead])
async def get_entity_history(entity_id: str, session: SessionDep) -> list[HistoryEvent]:
    store = PostgresAuditStore(session)
    return await store.list_events(entity_id)


@router.get("/controls/kill-switch", response_model=SystemControlRead)
async def get_kill_switch(session: SessionDep) -> SystemControl:
    ctrl = await session.get(SystemControl, "global_kill_switch")
    if ctrl is None:
        raise NotFoundError("system_control", "global_kill_switch")
    return ctrl


@router.put("/controls/kill-switch", response_model=SystemControlRead)
async def set_kill_switch(body: SystemControlUpdate, session: SessionDep) -> SystemControl:
    ctrl = await session.get(SystemControl, "global_kill_switch")
    if ctrl is None:
        ctrl = SystemControl(
            key="global_kill_switch",
            is_enabled=body.is_enabled,
            updated_by=body.updated_by,
            reason=body.reason,
        )
        session.add(ctrl)
    else:
        ctrl.is_enabled = body.is_enabled
        ctrl.updated_by = body.updated_by
        ctrl.reason = body.reason
    await session.flush()
    await session.refresh(ctrl)
    return ctrl


@router.get("/ops/outbox", response_model=list[OutboxEventRead])
async def get_outbox_events(
    session: SessionDep,
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[OutboxEvent]:
    return await list_outbox_events(session, status=status, limit=limit)


@router.post("/ops/outbox/dispatch")
async def dispatch_outbox(
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    return await dispatch_pending_outbox_events(session, limit=limit)


@router.get("/ops/self-alerts")
async def get_platform_self_alerts(
    session: SessionDep,
    cfg: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Evaluate the 3 platform self-observability alerts live (R13)."""
    pending = int(
        (
            await session.execute(
                select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "pending")
            )
        ).scalar_one()
        or 0
    )
    failed = int(
        (
            await session.execute(
                select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == "failed")
            )
        ).scalar_one()
        or 0
    )
    blocks = int(
        (
            await session.execute(
                select(func.count())
                .select_from(AgentTrajectory)
                .where(AgentTrajectory.guardrail_decision != "allow")
            )
        ).scalar_one()
        or 0
    )
    alerts = evaluate_platform_self_alerts(
        api_error_rate=platform_metrics.error_rate(),
        outbox_pending=pending,
        outbox_failed=failed,
        guardrail_block_total=blocks,
    )
    return {
        "instance_id": cfg.INSTANCE_ID,
        "any_firing": any(a["firing"] for a in alerts),
        "alerts": alerts,
    }


@router.get("/ops/token-usage")
async def get_llm_token_usage(
    session: SessionDep,
    cfg: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Aggregate live LLM token usage and estimated cost across all recorded agent trajectories."""
    agg_stmt = select(
        func.coalesce(func.sum(AgentTrajectory.tokens_used), 0),
        func.count(AgentTrajectory.id),
        func.count(func.distinct(AgentTrajectory.incident_id)),
        func.coalesce(func.sum(AgentTrajectory.duration_ms), 0),
    ).where(AgentTrajectory.tokens_used > 0)
    total_tokens, llm_calls, incidents_count, total_duration_ms = (
        await session.execute(agg_stmt)
    ).one()

    total_tokens_int = int(total_tokens or 0)
    llm_calls_int = int(llm_calls or 0)
    incidents_int = int(incidents_count or 0)
    # Blended Gemini 2.5 Flash estimate (~$0.50 per 1M tokens) for operator cost visibility.
    estimated_cost_usd = round((total_tokens_int / 1_000_000) * 0.50, 6)

    per_inc_stmt = (
        select(
            AgentTrajectory.incident_id,
            func.coalesce(func.sum(AgentTrajectory.tokens_used), 0).label("tokens"),
            func.count(AgentTrajectory.id).label("calls"),
        )
        .where(AgentTrajectory.tokens_used > 0)
        .group_by(AgentTrajectory.incident_id)
        .order_by(func.sum(AgentTrajectory.tokens_used).desc())
        .limit(10)
    )
    by_incident = [
        {"incident_id": row[0], "tokens_used": int(row[1]), "llm_calls": int(row[2])}
        for row in (await session.execute(per_inc_stmt)).all()
    ]

    return {
        "model": cfg.GEMINI_MODEL,
        "reasoning_adapter": cfg.REASONING_ADAPTER,
        "total_tokens": total_tokens_int,
        "total_llm_calls": llm_calls_int,
        "incidents_analyzed": incidents_int,
        "avg_tokens_per_call": round(total_tokens_int / llm_calls_int, 1) if llm_calls_int else 0.0,
        "total_duration_ms": int(total_duration_ms or 0),
        "budget_per_run": 8000,
        "estimated_cost_usd": estimated_cost_usd,
        "by_incident": by_incident,
    }
