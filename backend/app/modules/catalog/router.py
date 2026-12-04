from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.exceptions.errors import NotFoundError
from app.db.session import SessionDep
from app.modules.catalog.models import ChangeEvent, Service, SloBurnTier, SloConfig
from app.modules.catalog.schemas import (
    ChangeEventRead,
    ServiceRead,
    SloConfigRead,
    SloConfigUpdate,
)

router = APIRouter(tags=["catalog"])


@router.get("/services", response_model=list[ServiceRead])
async def list_services(session: SessionDep) -> list[Service]:
    result = await session.execute(select(Service).order_by(Service.id))
    return list(result.scalars().all())


@router.get("/slo", response_model=list[SloConfigRead])
async def list_slo_configs(session: SessionDep) -> list[SloConfig]:
    stmt = (
        select(SloConfig)
        .options(selectinload(SloConfig.burn_tiers))
        .order_by(SloConfig.service_id)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


@router.patch("/slo/{service_id}", response_model=SloConfigRead)
async def update_slo_config(
    service_id: str,
    body: SloConfigUpdate,
    session: SessionDep,
) -> SloConfig:
    stmt = (
        select(SloConfig)
        .options(selectinload(SloConfig.burn_tiers))
        .where(SloConfig.service_id == service_id)
    )
    slo = (await session.execute(stmt)).scalar_one_or_none()
    if slo is None:
        raise NotFoundError("SLO config for service", service_id)

    updates = body.model_dump(exclude_unset=True)
    tiers_data = updates.pop("burn_tiers", None)
    for field, value in updates.items():
        setattr(slo, field, value)

    if tiers_data is not None:
        slo.burn_tiers.clear()
        await session.flush()
        slo.burn_tiers.extend(
            SloBurnTier(
                tier=t["tier"],
                long_window_minutes=t["long_window_minutes"],
                short_window_minutes=t["short_window_minutes"],
                burn_rate_threshold=t["burn_rate_threshold"],
            )
            for t in tiers_data
        )

    await session.flush()
    await session.refresh(slo, attribute_names=["burn_tiers", "updated_at"])
    return slo


@router.get("/revisions", response_model=list[ChangeEventRead])
async def list_revisions(
    session: SessionDep,
    mesh_object_id: str | None = Query(default=None),
    source_type: str | None = Query(default=None),
) -> list[ChangeEvent]:
    stmt = select(ChangeEvent).order_by(ChangeEvent.committed_at.desc())
    if mesh_object_id is not None:
        stmt = stmt.where(ChangeEvent.mesh_object_id == mesh_object_id)
    if source_type is not None:
        stmt = stmt.where(ChangeEvent.source_type == source_type)
    result = await session.execute(stmt)
    return list(result.scalars().all())
