"""Postgres adapter implementing the domain AuditStore port (append-only)."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ops.models import HistoryEvent


def _infer_entity_type(entity_id: str) -> str:
    upper = entity_id.upper()
    if upper.startswith("PLAN-"):
        return "plan"
    if upper.startswith("ACT-"):
        return "action"
    return "incident"


class PostgresAuditStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append_event(
        self,
        entity_id: str,
        event_type: str,
        actor: str,
        timestamp: datetime,
        note: str,
        payload: dict[str, Any] | None = None,
        *,
        entity_type: str | None = None,
        actor_role: str | None = None,
    ) -> None:
        ts_utc = timestamp.astimezone(UTC) if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)
        event = HistoryEvent(
            entity_type=entity_type or _infer_entity_type(entity_id),
            entity_id=entity_id,
            event_type=event_type,
            actor=actor,
            actor_role=actor_role,
            note=note,
            payload=payload,
            occurred_at=ts_utc,
        )
        self._session.add(event)
        await self._session.flush()

    async def list_events(self, entity_id: str) -> list[HistoryEvent]:
        stmt = (
            select(HistoryEvent)
            .where(HistoryEvent.entity_id == entity_id)
            .order_by(HistoryEvent.occurred_at.asc())
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())
