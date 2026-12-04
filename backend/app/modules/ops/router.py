from fastapi import APIRouter

from app.core.exceptions.errors import NotFoundError
from app.db.session import SessionDep
from app.modules.ops.audit_store import PostgresAuditStore
from app.modules.ops.models import HistoryEvent, SystemControl
from app.modules.ops.schemas import (
    HistoryEventRead,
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
