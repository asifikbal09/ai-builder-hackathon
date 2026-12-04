"""Fixture-backed adapters for MetricsQuery, LogQuery, TraceQuery, and ChangeEvent.

Acts as the Anti-Corruption Layer (Section 19) for fixture telemetry:
- Decodes both compact columnar (`scenario-*.compact.json`) and verbose formats.
- Normalizes offset-aware timestamps and second offsets to UTC.
- Normalizes legacy OTel span attributes and vendor metric label aliases at the boundary.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.domain.models import (
    ConfigRevision,
    LogLine,
    MetricSeries,
    RequestObservation,
    TraceSpan,
)

# Legacy -> canonical OTel semantic convention attribute names (Section 19 ACL).
_SPAN_ATTR_ALIASES: dict[str, str] = {
    "http.status_code": "http.response.status_code",
    "http.method": "http.request.method",
    "http.url": "url.full",
    "http.target": "url.path",
    "net.peer.name": "server.address",
}

# Vendor metric label aliases -> canonical keys (original labels are preserved).
_METRIC_LABEL_ALIASES: dict[str, str] = {
    "destination_service_name": "service",
    "destination_canonical_service": "service",
    "response_code": "status",
}


def to_utc(value: str | float | datetime, window_start: datetime | None = None) -> datetime:
    """Convert an ISO-8601 offset-aware timestamp or second-offset into UTC."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if window_start is None:
            raise ValueError("Numeric timestamp offset requires window_start")
        return window_start.astimezone(UTC) + timedelta(seconds=float(value))

    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise TypeError(f"Unsupported timestamp value: {value!r}")

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"Timestamp must carry an explicit UTC offset: {value!r}")
    return parsed.astimezone(UTC)


def normalize_span_attributes(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Translate legacy OTel span attribute names to current semconv at the boundary."""
    if not raw:
        return {}
    normalized: dict[str, Any] = {}
    for key, val in raw.items():
        canonical = _SPAN_ATTR_ALIASES.get(key, key)
        if canonical not in normalized:
            normalized[canonical] = val
    return normalized


def normalize_metric_labels(raw: dict[str, Any] | None) -> dict[str, str]:
    """Stringify metric labels and populate canonical alias keys when absent."""
    if not raw:
        return {}
    normalized = {str(k): str(v) for k, v in raw.items()}
    for vendor_key, canonical_key in _METRIC_LABEL_ALIASES.items():
        if vendor_key in normalized and canonical_key not in normalized:
            normalized[canonical_key] = normalized[vendor_key]
    return normalized


def _parse_window_start(data: dict[str, Any]) -> datetime | None:
    window = data.get("window")
    if isinstance(window, dict) and window.get("start") is not None:
        return to_utc(window["start"])
    return None


def parse_request_observations(
    raw: dict[str, Any] | list[dict[str, Any]] | None,
    window_start: datetime | None = None,
) -> list[RequestObservation]:
    """Decode compact columnar or verbose request_observations into domain objects."""
    if not raw:
        return []

    records: list[dict[str, Any]]
    if isinstance(raw, dict):
        columns = raw.get("columns", [])
        rows = raw.get("rows", [])
        records = [
            dict(zip(columns, row, strict=True), id=f"REQ-{idx:05d}")
            for idx, row in enumerate(rows, start=1)
        ]
    elif isinstance(raw, list):
        records = raw
    else:
        raise TypeError(f"Invalid request_observations payload: {type(raw).__name__}")

    observations: list[RequestObservation] = []
    for idx, rec in enumerate(records, start=1):
        obs_id = str(rec.get("id") or f"REQ-{idx:05d}")
        observations.append(
            RequestObservation(
                id=obs_id,
                timestamp=to_utc(rec["timestamp"], window_start),
                route=str(rec["route"]),
                service=str(rec["service"]),
                outcome=str(rec["outcome"]),
                attempt_number=int(rec["attempt_number"]),
                is_canary=bool(rec["is_canary"]),
                mesh_rejected=bool(rec["mesh_rejected"]),
                latency_ms=float(rec["latency_ms"]),
                merchant_id=str(rec["merchant_id"]) if rec.get("merchant_id") is not None else None,
            )
        )
    return observations


def parse_metric_series(
    raw: list[dict[str, Any]] | None,
    window_start: datetime | None = None,
) -> list[MetricSeries]:
    if not raw:
        return []
    result: list[MetricSeries] = []
    for item in raw:
        labels = normalize_metric_labels(item.get("labels"))
        exemplar = item.get("exemplar_trace_id") or labels.get("trace_id")
        if exemplar is None and isinstance(item.get("exemplar"), dict):
            exemplar = item["exemplar"].get("trace_id")
        result.append(
            MetricSeries(
                id=str(item["id"]),
                name=str(item["name"]),
                labels=labels,
                window_start=to_utc(item["window_start"], window_start),
                window_end=to_utc(item["window_end"], window_start),
                value=float(item["value"]),
                exemplar_trace_id=str(exemplar) if exemplar is not None else None,
            )
        )
    return result


def parse_log_lines(
    raw: list[dict[str, Any]] | None,
    window_start: datetime | None = None,
) -> list[LogLine]:
    if not raw:
        return []
    result: list[LogLine] = []
    for item in raw:
        attrs = dict(item.get("attributes") or {})
        req_id = item.get("request_id") or item.get("x_request_id") or attrs.get("x-request-id")
        result.append(
            LogLine(
                id=str(item["id"]),
                timestamp=to_utc(item["timestamp"], window_start),
                service=str(item["service"]),
                level=str(item["level"]),
                message=str(item["message"]),
                trace_id=str(item["trace_id"]) if item.get("trace_id") is not None else None,
                request_id=str(req_id) if req_id is not None else None,
                attributes=attrs,
            )
        )
    return result


def parse_trace_spans(raw: list[dict[str, Any]] | None) -> list[TraceSpan]:
    if not raw:
        return []
    return [
        TraceSpan(
            id=str(item["id"]),
            trace_id=str(item["trace_id"]),
            span_id=str(item["span_id"]),
            parent_span_id=(
                str(item["parent_span_id"]) if item.get("parent_span_id") is not None else None
            ),
            service=str(item["service"]),
            span_kind=str(item["span_kind"]),
            status_code=int(item["status_code"]),
            attributes=normalize_span_attributes(item.get("attributes")),
        )
        for item in raw
    ]


def parse_config_revisions(
    raw: list[dict[str, Any]] | None,
    window_start: datetime | None = None,
) -> list[ConfigRevision]:
    if not raw:
        return []
    return [
        ConfigRevision(
            id=str(item["id"]),
            repository=str(item.get("repository", "")),
            path=str(item.get("path", "")),
            object_kind=str(item["object_kind"]),
            object_name=str(item["object_name"]),
            field=str(item["field"]),
            previous_value=str(item["previous_value"]),
            current_value=str(item["current_value"]),
            commit_sha=str(item.get("commit_sha", "")),
            author=str(item["author"]),
            committed_at=to_utc(item["committed_at"], window_start),
            message=str(item.get("message", "")),
            is_emergency=bool(item.get("is_emergency", False)),
            source_type=str(item.get("source_type", "git")),
            actor_type=str(item.get("actor_type", "human")),
            merged_at=(
                to_utc(item["merged_at"], window_start) if item.get("merged_at") is not None else None
            ),
            synced_at=(
                to_utc(item["synced_at"], window_start) if item.get("synced_at") is not None else None
            ),
        )
        for item in raw
    ]


def _matches_service(candidate: str | None, requested: str) -> bool:
    if not requested or requested == "*":
        return True
    return candidate == requested


def _matches_target(rev: ConfigRevision, target: str | None) -> bool:
    if not target or target == "*":
        return True
    fq_name = f"{rev.object_kind}/{rev.object_name}"
    return target in (fq_name, rev.object_name, rev.path)


class FixtureTelemetryAdapter:
    """In-memory adapter implementing MetricsQuery, LogQuery, TraceQuery, and ChangeEvent."""

    def __init__(
        self,
        *,
        requests: list[RequestObservation],
        metrics: list[MetricSeries],
        logs: list[LogLine],
        traces: list[TraceSpan],
        changes: list[ConfigRevision],
        scenario_id: str | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> None:
        self.scenario_id = scenario_id
        self.window_start = window_start
        self.window_end = window_end
        self._requests = requests
        self._metrics = metrics
        self._logs = logs
        self._traces = traces
        self._changes = changes

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        scenario_id: str | None = None,
    ) -> FixtureTelemetryAdapter:
        window_start = _parse_window_start(data)
        window = data.get("window")
        window_end = (
            to_utc(window["end"])
            if isinstance(window, dict) and window.get("end") is not None
            else None
        )
        raw_changes = data.get("config_revisions")
        if raw_changes is None:
            raw_changes = data.get("change_events")

        return cls(
            scenario_id=scenario_id or data.get("scenario_id") or data.get("id"),
            window_start=window_start,
            window_end=window_end,
            requests=parse_request_observations(data.get("request_observations"), window_start),
            metrics=parse_metric_series(data.get("metric_series"), window_start),
            logs=parse_log_lines(data.get("log_lines"), window_start),
            traces=parse_trace_spans(data.get("trace_spans")),
            changes=parse_config_revisions(raw_changes, window_start),
        )

    @classmethod
    def from_file(cls, path: Path | str) -> FixtureTelemetryAdapter:
        file_path = Path(path)
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return cls.from_dict(data)

    @classmethod
    def from_scenario(
        cls,
        scenario_id: str,
        fixtures_dir: Path | str,
        *,
        prefer_corrected: bool = False,
    ) -> FixtureTelemetryAdapter:
        """Resolve a scenario fixture file without silently substituting unknown IDs."""
        path = resolve_scenario_path(
            scenario_id, Path(fixtures_dir), prefer_corrected=prefer_corrected
        )
        return cls.from_file(path)

    async def query_metrics(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[MetricSeries]:
        start_utc = to_utc(window_start)
        end_utc = to_utc(window_end)
        return [
            m
            for m in self._metrics
            if _matches_service(m.labels.get("service"), service)
            and m.window_end >= start_utc
            and m.window_start <= end_utc
        ]

    async def query_requests(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[RequestObservation]:
        start_utc = to_utc(window_start)
        end_utc = to_utc(window_end)
        return [
            r
            for r in self._requests
            if _matches_service(r.service, service)
            and start_utc <= r.timestamp <= end_utc
        ]

    async def query_logs(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[LogLine]:
        start_utc = to_utc(window_start)
        end_utc = to_utc(window_end)
        return [
            line
            for line in self._logs
            if _matches_service(line.service, service)
            and start_utc <= line.timestamp <= end_utc
        ]

    async def query_traces(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[TraceSpan]:
        # TraceSpan has no top-level timestamp in the Section 10 schema;
        # filter by service (and optional span start timestamp attribute if present).
        start_utc = to_utc(window_start)
        end_utc = to_utc(window_end)
        result: list[TraceSpan] = []
        for span in self._traces:
            if not _matches_service(span.service, service):
                continue
            raw_ts = span.attributes.get("timestamp")
            if raw_ts is not None:
                span_ts = to_utc(raw_ts, self.window_start)
                if not (start_utc <= span_ts <= end_utc):
                    continue
            result.append(span)
        return result

    async def list_changes(
        self, target: str | None, window_start: datetime, window_end: datetime
    ) -> list[ConfigRevision]:
        start_utc = to_utc(window_start)
        end_utc = to_utc(window_end)
        return [
            rev
            for rev in self._changes
            if _matches_target(rev, target) and start_utc <= rev.committed_at <= end_utc
        ]


def resolve_scenario_path(
    scenario_id: str,
    fixtures_dir: Path,
    *,
    prefer_corrected: bool = False,
) -> Path:
    """Locate a scenario fixture file under fixtures_dir or raise FileNotFoundError."""
    clean_id = scenario_id.strip()
    if not clean_id:
        raise FileNotFoundError("Scenario ID must not be empty")

    # 1. Check index.json if present.
    index_path = fixtures_dir / "index.json"
    if index_path.is_file():
        index_data = json.loads(index_path.read_text(encoding="utf-8"))
        entries = index_data.get("scenarios", index_data) if isinstance(index_data, dict) else index_data
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and str(entry.get("id", "")).upper() == clean_id.upper():
                    file_name = entry.get("file") or entry.get("file_name")
                    if file_name:
                        if prefer_corrected:
                            corrected = fixtures_dir / "corrected" / Path(file_name).name
                            if corrected.is_file():
                                return corrected
                        candidate = fixtures_dir / file_name
                        if candidate.is_file():
                            return candidate

    # 2. Search standard filenames across known subdirectories.
    search_dirs = (
        [fixtures_dir / "corrected", fixtures_dir, fixtures_dir / "advanced", fixtures_dir / "agentic"]
        if prefer_corrected
        else [fixtures_dir, fixtures_dir / "corrected", fixtures_dir / "advanced", fixtures_dir / "agentic"]
    )
    filenames = [
        f"scenario-{clean_id}.compact.json",
        f"scenario-{clean_id.upper()}.compact.json",
        f"scenario-{clean_id}.json",
        f"scenario-{clean_id.upper()}.json",
    ]
    for directory in search_dirs:
        for name in filenames:
            candidate = directory / name
            if candidate.is_file():
                return candidate

    raise FileNotFoundError(f"Scenario fixture '{scenario_id}' not found in {fixtures_dir}")
