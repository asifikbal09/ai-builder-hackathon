"""Live telemetry adapters for Prometheus, Loki, and Tempo (R7, Section 19).

Implements the same MetricsQuery, LogQuery, TraceQuery, and ChangeEvent ports as
FixtureTelemetryAdapter and reuses the Anti-Corruption Layer normalization functions.
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.domain.models import (
    ConfigRevision,
    LogLine,
    MetricSeries,
    RequestObservation,
    TraceSpan,
)
from app.integrations.telemetry.fixture import (
    FixtureTelemetryAdapter,
    normalize_metric_labels,
    normalize_span_attributes,
    to_utc,
)


def _http_get_json_sync(url: str, timeout_s: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        parsed = json.loads(resp.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise TypeError(f"Expected JSON object from {url}")
        return parsed


def parse_prometheus_matrix(
    payload: dict[str, Any],
    *,
    window_start: datetime,
    window_end: datetime,
) -> list[MetricSeries]:
    """Translate Prometheus query_range matrix payload into domain MetricSeries via ACL."""
    results = payload.get("data", {}).get("result", [])
    series: list[MetricSeries] = []
    for idx, item in enumerate(results, start=1):
        metric_meta = dict(item.get("metric") or {})
        name = str(metric_meta.pop("__name__", "unknown_metric"))
        labels = normalize_metric_labels(metric_meta)
        values = item.get("values") or []
        val = float(values[-1][1]) if values else float(item.get("value", [0, 0])[1])
        series.append(
            MetricSeries(
                id=f"PROM-{idx:04d}",
                name=name,
                labels=labels,
                window_start=to_utc(window_start),
                window_end=to_utc(window_end),
                value=val,
            )
        )
    return series


def parse_loki_streams(payload: dict[str, Any]) -> list[LogLine]:
    """Translate Loki query_range streams payload into domain LogLine objects."""
    streams = payload.get("data", {}).get("result", [])
    lines: list[LogLine] = []
    idx = 0
    for stream in streams:
        labels = dict(stream.get("stream") or {})
        service = str(labels.get("service") or labels.get("app") or "unknown")
        level = str(labels.get("level") or "INFO").upper()
        for ts_ns_str, msg in stream.get("values") or []:
            idx += 1
            ts_utc = datetime.fromtimestamp(int(ts_ns_str) / 1_000_000_000, tz=UTC)
            attrs: dict[str, Any] = dict(labels)
            trace_id: str | None = str(labels["trace_id"]) if labels.get("trace_id") else None
            request_id: str | None = str(labels["request_id"]) if labels.get("request_id") else None
            # Parse JSON log lines when present to extract trace_id/request_id/response_flags.
            if isinstance(msg, str) and msg.strip().startswith("{"):
                try:
                    parsed = json.loads(msg)
                    if isinstance(parsed, dict):
                        attrs.update(parsed)
                        trace_id = trace_id or (
                            str(parsed["trace_id"]) if parsed.get("trace_id") else None
                        )
                        request_id = request_id or (
                            str(parsed["x-request-id"]) if parsed.get("x-request-id") else None
                        )
                except json.JSONDecodeError:
                    pass
            lines.append(
                LogLine(
                    id=f"LOKI-{idx:05d}",
                    timestamp=ts_utc,
                    service=service,
                    level=level,
                    message=str(msg),
                    trace_id=trace_id,
                    request_id=request_id,
                    attributes=attrs,
                )
            )
    return lines


def parse_tempo_trace(payload: dict[str, Any]) -> list[TraceSpan]:
    """Translate Tempo OTLP trace JSON into domain TraceSpan objects via ACL."""
    spans: list[TraceSpan] = []
    idx = 0
    for batch in payload.get("batches", []):
        resource_attrs = {
            a["key"]: next(iter(a.get("value", {}).values()), None)
            for a in batch.get("resource", {}).get("attributes", [])
            if "key" in a
        }
        service = str(resource_attrs.get("service.name", "unknown"))
        for scope_span in batch.get("scopeSpans", []):
            for raw_span in scope_span.get("spans", []):
                idx += 1
                raw_attrs = {
                    a["key"]: next(iter(a.get("value", {}).values()), None)
                    for a in raw_span.get("attributes", [])
                    if "key" in a
                }
                norm_attrs = normalize_span_attributes(raw_attrs)
                status_code = int(norm_attrs.get("http.response.status_code") or 200)
                raw_kind = str(raw_span.get("kind", "SPAN_KIND_INTERNAL"))
                span_kind = raw_kind.replace("SPAN_KIND_", "").upper()
                spans.append(
                    TraceSpan(
                        id=f"TEMPO-{idx:05d}",
                        trace_id=str(raw_span.get("traceId", "")),
                        span_id=str(raw_span.get("spanId", "")),
                        parent_span_id=(
                            str(raw_span["parentSpanId"]) if raw_span.get("parentSpanId") else None
                        ),
                        service=service,
                        span_kind=span_kind,
                        status_code=status_code,
                        attributes=norm_attrs,
                    )
                )
    return spans


class LiveTelemetryAdapter:
    """Live HTTP adapter for Prometheus, Loki, and Tempo implementing domain telemetry ports."""

    def __init__(
        self,
        *,
        prometheus_url: str,
        loki_url: str,
        tempo_url: str,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> None:
        self.scenario_id: str | None = "LIVE"
        self.prometheus_url = prometheus_url.rstrip("/")
        self.loki_url = loki_url.rstrip("/")
        self.tempo_url = tempo_url.rstrip("/")
        self.window_start = window_start
        self.window_end = window_end

    async def query_metrics(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[MetricSeries]:
        selector = "" if service in ("", "*") else f'service="{service}"'
        promql = f"{{{selector}}}" if selector else "{__name__=~'http_requests.*|upstream_.*'}"
        params = urllib.parse.urlencode(
            {
                "query": promql,
                "start": str(int(to_utc(window_start).timestamp())),
                "end": str(int(to_utc(window_end).timestamp())),
                "step": "60s",
            }
        )
        payload = await asyncio.to_thread(
            _http_get_json_sync, f"{self.prometheus_url}/api/v1/query_range?{params}"
        )
        return parse_prometheus_matrix(payload, window_start=window_start, window_end=window_end)

    async def query_requests(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[RequestObservation]:
        # Live Prometheus/Loki stack aggregates request metrics; raw per-request rows are empty.
        del service, window_start, window_end
        return []

    async def query_logs(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[LogLine]:
        logql = '{service=~".+"}' if service in ("", "*") else f'{{service="{service}"}}'
        params = urllib.parse.urlencode(
            {
                "query": logql,
                "start": str(int(to_utc(window_start).timestamp() * 1_000_000_000)),
                "end": str(int(to_utc(window_end).timestamp() * 1_000_000_000)),
                "limit": "200",
            }
        )
        payload = await asyncio.to_thread(
            _http_get_json_sync, f"{self.loki_url}/loki/api/v1/query_range?{params}"
        )
        return parse_loki_streams(payload)

    async def query_traces(
        self, service: str, window_start: datetime, window_end: datetime
    ) -> list[TraceSpan]:
        params = urllib.parse.urlencode(
            {
                "start": str(int(to_utc(window_start).timestamp())),
                "end": str(int(to_utc(window_end).timestamp())),
                "limit": "20",
                **({} if service in ("", "*") else {"tags": f"service.name={service}"}),
            }
        )
        search_res = await asyncio.to_thread(
            _http_get_json_sync, f"{self.tempo_url}/api/search?{params}"
        )
        spans: list[TraceSpan] = []
        for tr in search_res.get("traces", [])[:10]:
            tid = tr.get("traceID")
            if not tid:
                continue
            trace_payload = await asyncio.to_thread(
                _http_get_json_sync, f"{self.tempo_url}/api/traces/{tid}"
            )
            spans.extend(parse_tempo_trace(trace_payload))
        return spans

    async def list_changes(
        self, target: str | None, window_start: datetime, window_end: datetime
    ) -> list[ConfigRevision]:
        del target, window_start, window_end
        return []


def build_telemetry_adapter(
    settings: Settings,
    *,
    scenario_id: str | None = None,
    prefer_corrected: bool = False,
) -> FixtureTelemetryAdapter | LiveTelemetryAdapter:
    """Select Fixture or Live telemetry adapter purely via TELEMETRY_ADAPTER config (Section 19)."""
    mode = settings.TELEMETRY_ADAPTER.strip().lower()
    if mode == "live":
        return LiveTelemetryAdapter(
            prometheus_url=settings.PROMETHEUS_URL,
            loki_url=settings.LOKI_URL,
            tempo_url=settings.TEMPO_URL,
        )
    if mode == "fixture":
        if not scenario_id:
            raise ValueError("scenario_id is required when TELEMETRY_ADAPTER=fixture")
        return FixtureTelemetryAdapter.from_scenario(
            scenario_id, Path(settings.FIXTURES_DIR), prefer_corrected=prefer_corrected
        )
    raise ValueError(f"Unsupported TELEMETRY_ADAPTER: {mode!r}")
