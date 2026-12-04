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
