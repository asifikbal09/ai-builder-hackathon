"""Transactional Outbox dispatcher (callable via API or standalone worker process)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.all_models  # noqa: F401
from app.db.session import SessionLocal
from app.modules.ops.models import OutboxEvent

logger = logging.getLogger("uvicorn.error")


async def list_outbox_events(
    session: AsyncSession,
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[OutboxEvent]:
    stmt = select(OutboxEvent).order_by(OutboxEvent.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(OutboxEvent.status == status)
    return list((await session.execute(stmt)).scalars().all())


async def dispatch_pending_outbox_events(
    session: AsyncSession,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Claim and dispatch pending OutboxEvent rows using SKIP LOCKED semantics."""
    stmt = (
        select(OutboxEvent)
        .where(OutboxEvent.status == "pending")
        .order_by(OutboxEvent.created_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    events = list((await session.execute(stmt)).scalars().all())
    now = datetime.now(UTC)
    dispatched_ids: list[str] = []

    for event in events:
        event.attempts += 1
        event.status = "dispatched"
        event.dispatched_at = now
        dispatched_ids.append(str(event.id))

    await session.commit()
    return {
        "dispatched_count": len(dispatched_ids),
        "dispatched_ids": dispatched_ids,
    }


async def run_worker_forever(poll_interval_seconds: float = 2.0) -> None:
    """Standalone background worker entrypoint (python -m app.modules.ops.outbox_worker)."""
    logger.info("Outbox worker started (poll_interval=%.1fs)", poll_interval_seconds)
    while True:
        async with SessionLocal() as session:
            result = await dispatch_pending_outbox_events(session)
            if result["dispatched_count"] > 0:
                logger.info("Dispatched %d outbox event(s)", result["dispatched_count"])
        await asyncio.sleep(poll_interval_seconds)


if __name__ == "__main__":
    asyncio.run(run_worker_forever())
