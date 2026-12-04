"""Transactional Outbox dispatcher (callable via API or standalone worker process).

Supports optional HTTP webhook delivery when OUTBOX_WEBHOOK_URL is configured, with
bounded retry attempts (marking rows 'failed' after OUTBOX_MAX_ATTEMPTS).
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.all_models  # noqa: F401
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.modules.ops.models import OutboxEvent

logger = logging.getLogger("uvicorn.error")

OutboxDeliverer = Callable[[OutboxEvent], Awaitable[None]]


def _post_webhook_sync(url: str, body: dict[str, Any], timeout_s: float = 5.0) -> None:
    data = json.dumps(body, default=str).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "cha-bagan-ops-outbox/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"Webhook returned HTTP {resp.status}")


async def _default_deliver(event: OutboxEvent) -> None:
    webhook_url = get_settings().OUTBOX_WEBHOOK_URL.strip()
    if not webhook_url:
        return
    envelope = {
        "id": str(event.id),
        "aggregate_id": event.aggregate_id,
        "topic": event.topic,
        "payload": event.payload,
        "attempt": event.attempts + 1,
    }
    await asyncio.to_thread(_post_webhook_sync, webhook_url, envelope)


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
    deliver: OutboxDeliverer | None = None,
    max_attempts: int | None = None,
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
    deliver_fn = deliver or _default_deliver
    cap = max_attempts if max_attempts is not None else get_settings().OUTBOX_MAX_ATTEMPTS

    dispatched_ids: list[str] = []
    failed_ids: list[str] = []

    for event in events:
        event.attempts += 1
        try:
            await deliver_fn(event)
        except Exception as exc:  # noqa: BLE001 — isolate per-event delivery failures
            logger.warning(
                "Outbox delivery failed for %s (attempt %d/%d): %s",
                event.id,
                event.attempts,
                cap,
                exc,
            )
            if event.attempts >= cap:
                event.status = "failed"
                failed_ids.append(str(event.id))
            continue

        event.status = "dispatched"
        event.dispatched_at = now
        dispatched_ids.append(str(event.id))

    await session.commit()
    return {
        "dispatched_count": len(dispatched_ids),
        "dispatched_ids": dispatched_ids,
        "failed_count": len(failed_ids),
        "failed_ids": failed_ids,
    }


async def run_worker_forever(poll_interval_seconds: float = 2.0) -> None:
    """Standalone background worker entrypoint (python -m app.modules.ops.outbox_worker)."""
    logger.info("Outbox worker started (poll_interval=%.1fs)", poll_interval_seconds)
    while True:
        async with SessionLocal() as session:
            result = await dispatch_pending_outbox_events(session)
            if result["dispatched_count"] > 0 or result["failed_count"] > 0:
                logger.info(
                    "Outbox tick: dispatched=%d failed=%d",
                    result["dispatched_count"],
                    result["failed_count"],
                )
        await asyncio.sleep(poll_interval_seconds)


if __name__ == "__main__":
    asyncio.run(run_worker_forever())
