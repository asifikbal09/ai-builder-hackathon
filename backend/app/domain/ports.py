from datetime import datetime
from typing import Any, Protocol

from app.domain.models import (
    ConfigRevision,
    LogLine,
    MetricSeries,
    RequestObservation,
    TraceSpan,
)


class MetricsQuery(Protocol):
    async def query_metrics(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[MetricSeries]: ...

    async def query_requests(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[RequestObservation]: ...


class LogQuery(Protocol):
    async def query_logs(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[LogLine]: ...


class TraceQuery(Protocol):
    async def query_traces(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[TraceSpan]: ...


class ChangeEvent(Protocol):
    async def list_changes(
        self, target: str | None, window_start: datetime, window_end: datetime
    ) -> list[ConfigRevision]: ...


class Remediation(Protocol):
    async def execute(
        self, action: str, target: str, idempotency_key: str, params: dict[str, Any]
    ) -> dict[str, Any]: ...


class Reasoning(Protocol):
    async def analyze(self, system: str, prompt: str) -> dict[str, Any]: ...


class Notification(Protocol):
    async def notify(self, channel: str, payload: dict[str, Any]) -> None: ...


class AuditStore(Protocol):
    async def append_event(
        self,
        entity_id: str,
        event_type: str,
        actor: str,
        timestamp: datetime,
        note: str,
        payload: dict[str, Any] | None = None,
    ) -> None: ...


class Clock(Protocol):
    def now_utc(self) -> datetime: ...


class IncidentCommand(Protocol):
    async def run_scenario(self, scenario_id: str) -> dict[str, Any]: ...
