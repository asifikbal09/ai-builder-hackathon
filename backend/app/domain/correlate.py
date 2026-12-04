"""Pure-domain telemetry correlation & failure-mode classification (R2, R9).

Joins metrics (including exemplars), logs, and traces across `trace_id`, `x-request-id`,
and normalized service/target labels, detects orphan CLIENT spans, classifies failure
modes via the `response_flags x reporter` matrix, and explicitly reports telemetry gaps.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from app.domain.models import LogLine, MetricSeries, TraceSpan

FailureMode = Literal[
    "upstream_overflow",
    "no_healthy_upstream",
    "upstream_request_timeout",
    "upstream_connection_termination",
    "mesh_rate_limited",
    "retry_limit_exceeded",
    "genuine_upstream_503",
    "latency_degradation",
    "unknown",
]

KNOWN_FLAGS: tuple[str, ...] = ("UO", "UH", "UT", "UC", "RL", "URX")

_FLAG_TO_MODE: dict[str, FailureMode] = {
    "UO": "upstream_overflow",
    "UH": "no_healthy_upstream",
    "UT": "upstream_request_timeout",
    "UC": "upstream_connection_termination",
    "RL": "mesh_rate_limited",
    "URX": "retry_limit_exceeded",
}

# Match standalone Envoy response flag tokens in access logs (e.g. "503 UO ..." or "flags=URX").
_LOG_FLAG_RE = re.compile(r"\b(UO|UH|UT|UC|RL|URX)\b")
_LOG_STATUS_RE = re.compile(r"\b(429|500|502|503|504)\b")
_LOG_REQ_ID_RE = re.compile(r"x-request-id[=:\s]+([A-Za-z0-9._-]+)", re.IGNORECASE)


@dataclass(frozen=True)
class FailureModeClassification:
    failure_mode: FailureMode
    response_flags: tuple[str, ...]
    reporter: str  # "source" | "destination" | "unknown"
    is_mesh_originated: bool
    has_orphan_client_spans: bool
    rationale: str


@dataclass(frozen=True)
class CorrelatedTraceGroup:
    join_key_type: Literal["trace_id", "x-request-id"]
    join_key: str
    span_ids: tuple[str, ...]
    log_ids: tuple[str, ...]
    metric_ids: tuple[str, ...]
    services: tuple[str, ...]
    peer_services: tuple[str, ...]
    response_flags: tuple[str, ...]
    orphan_client_span_ids: tuple[str, ...]


@dataclass(frozen=True)
class EvidenceGap:
    gap_id: str
    category: Literal[
        "missing_logs",
        "missing_traces",
        "missing_metrics",
        "broken_trace_join",
        "broken_exemplar_join",
        "unclassified_signal",
    ]
    severity: Literal["warning", "critical"]
    summary: str


@dataclass(frozen=True)
class CorrelationResult:
    service_id: str
    classification: FailureModeClassification
    correlated_groups: tuple[CorrelatedTraceGroup, ...]
    orphan_client_span_ids: tuple[str, ...]
    involved_services: tuple[str, ...]
    target_services: tuple[str, ...]
    supporting_metric_ids: tuple[str, ...]
    supporting_log_ids: tuple[str, ...]
    supporting_trace_ids: tuple[str, ...]
    evidence_gaps: tuple[EvidenceGap, ...] = field(default_factory=tuple)


def _extract_flags_from_str(raw: str | None) -> list[str]:
    if not raw or raw.strip() in ("-", ""):
        return []
    # Split comma-separated Envoy flags like "UO,URX" or match tokens in a log line.
    found = _LOG_FLAG_RE.findall(raw)
    return list(dict.fromkeys(found))


def _span_request_id(span: TraceSpan) -> str | None:
    for key in ("x-request-id", "http.request.header.x_request_id", "request_id"):
        val = span.attributes.get(key)
        if val:
            return str(val)
    return None


def _log_request_id(line: LogLine) -> str | None:
    if line.request_id:
        return line.request_id
    for key in ("x-request-id", "request_id"):
        val = line.attributes.get(key)
        if val:
            return str(val)
    match = _LOG_REQ_ID_RE.search(line.message)
    return match.group(1) if match else None


def _span_reporter(span: TraceSpan) -> str:
    explicit = span.attributes.get("reporter")
    if isinstance(explicit, str) and explicit.lower() in ("source", "destination"):
        return explicit.lower()
    kind = span.span_kind.upper()
    if kind == "CLIENT":
        return "source"
    if kind == "SERVER":
        return "destination"
    return "unknown"


def _log_reporter(line: LogLine) -> str:
    explicit = line.attributes.get("reporter")
    if isinstance(explicit, str) and explicit.lower() in ("source", "destination"):
        return explicit.lower()
    return "unknown"


def classify_failure_mode(
    *,
    response_flags: list[str],
    reporters: list[str],
    status_codes: list[int],
    has_orphan_client_spans: bool,
    has_server_5xx_spans: bool,
    metric_names: list[str],
    latency_breached: bool = False,
) -> FailureModeClassification:
    """Classify the dominant failure mode using the `response_flags x reporter` matrix."""
    flag_counts = Counter(f for f in response_flags if f in _FLAG_TO_MODE)
    reporter_counts = Counter(r for r in reporters if r in ("source", "destination"))
    dominant_reporter = reporter_counts.most_common(1)[0][0] if reporter_counts else "unknown"

    if flag_counts:
        # Priority: URX + UO/UT/UH -> keep all observed flags, pick highest-count (tie-break: UO/UH/UT/UC/RL/URX).
        priority = {"UO": 6, "UH": 5, "UT": 4, "UC": 3, "RL": 2, "URX": 1}
        dominant_flag = max(
            flag_counts.items(),
            key=lambda kv: (kv[1], priority.get(kv[0], 0)),
        )[0]
        mode = _FLAG_TO_MODE[dominant_flag]
        is_mesh = dominant_flag in ("UO", "UH", "UT", "UC", "RL", "URX")
        ordered_flags = tuple(sorted(flag_counts.keys(), key=lambda f: -priority.get(f, 0)))
        orphan_note = (
            " with orphan CLIENT span(s) confirming upstream never received the request"
            if has_orphan_client_spans
            else ""
        )
        return FailureModeClassification(
            failure_mode=mode,
            response_flags=ordered_flags,
            reporter=dominant_reporter,
            is_mesh_originated=is_mesh,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale=(
                f"Envoy response_flags={','.join(ordered_flags)} reported by "
                f"reporter={dominant_reporter} classifies as {mode}{orphan_note}."
            ),
        )

    # Metric-only fallback when Envoy flags are absent in logs/traces.
    metric_set = set(metric_names)
    if "upstream_cx_overflow" in metric_set or "upstream_rq_pending_overflow" in metric_set:
        return FailureModeClassification(
            failure_mode="upstream_overflow",
            response_flags=("UO",),
            reporter=dominant_reporter if dominant_reporter != "unknown" else "source",
            is_mesh_originated=True,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale="Overflow metrics (upstream_cx_overflow/upstream_rq_pending_overflow) indicate upstream_overflow.",
        )
    if "envoy_http_local_rate_limited" in metric_set:
        return FailureModeClassification(
            failure_mode="mesh_rate_limited",
            response_flags=("RL",),
            reporter=dominant_reporter if dominant_reporter != "unknown" else "destination",
            is_mesh_originated=True,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale="envoy_http_local_rate_limited metric indicates mesh_rate_limited.",
        )
    if "upstream_rq_retry" in metric_set and any(c >= 500 for c in status_codes):
        return FailureModeClassification(
            failure_mode="retry_limit_exceeded",
            response_flags=("URX",),
            reporter=dominant_reporter if dominant_reporter != "unknown" else "source",
            is_mesh_originated=True,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale="upstream_rq_retry paired with 5xx errors indicates retry_limit_exceeded.",
        )

    # Genuine upstream 503: 503/5xx with no Envoy response_flags and destination/SERVER evidence.
    has_503 = 503 in status_codes or any(c >= 500 for c in status_codes)
    if has_503 and (has_server_5xx_spans or dominant_reporter == "destination"):
        return FailureModeClassification(
            failure_mode="genuine_upstream_503",
            response_flags=(),
            reporter="destination",
            is_mesh_originated=False,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale=(
                "5xx/503 observed at destination SERVER span with no Envoy response_flags; "
                "classified as genuine_upstream_503 (application/upstream origin, not mesh)."
            ),
        )

    if latency_breached:
        return FailureModeClassification(
            failure_mode="latency_degradation",
            response_flags=(),
            reporter=dominant_reporter,
            is_mesh_originated=False,
            has_orphan_client_spans=has_orphan_client_spans,
            rationale="Latency p99 SLO breached without 5xx error flags; classified as latency_degradation.",
        )

    return FailureModeClassification(
        failure_mode="unknown",
        response_flags=(),
        reporter=dominant_reporter,
        is_mesh_originated=False,
        has_orphan_client_spans=has_orphan_client_spans,
        rationale="Insufficient response_flags, trace, or metric evidence to classify failure mode.",
    )


def detect_orphan_client_spans(spans: list[TraceSpan]) -> list[TraceSpan]:
    """Return error CLIENT spans that have no matching downstream SERVER span in the same trace."""
    by_trace: dict[str, list[TraceSpan]] = {}
    for sp in spans:
        by_trace.setdefault(sp.trace_id, []).append(sp)

    orphans: list[TraceSpan] = []
    for trace_spans in by_trace.values():
        server_parents = {
            sp.parent_span_id
            for sp in trace_spans
            if sp.span_kind.upper() == "SERVER" and sp.parent_span_id is not None
        }
        server_services = {
            sp.service for sp in trace_spans if sp.span_kind.upper() == "SERVER"
        }
        for sp in trace_spans:
            if sp.span_kind.upper() != "CLIENT":
                continue
            is_error = sp.status_code >= 500 or bool(
                _extract_flags_from_str(str(sp.attributes.get("response_flags", "")))
            )
            if not is_error:
                continue
            peer = sp.attributes.get("peer.service") or sp.attributes.get("server.address")
            has_child_server = sp.span_id in server_parents
            has_peer_server = bool(peer and str(peer) in server_services)
            if not has_child_server and not has_peer_server:
                orphans.append(sp)
    return orphans


def correlate_telemetry(
    *,
    service_id: str,
    metrics: list[MetricSeries],
    logs: list[LogLine],
    traces: list[TraceSpan],
    latency_breached: bool = False,
) -> CorrelationResult:
    """Join metrics, logs, and traces, classify failure mode, and report telemetry gaps."""
    gaps: list[EvidenceGap] = []
    if not metrics:
        gaps.append(
            EvidenceGap(
                gap_id="GAP-METRICS-MISSING",
                category="missing_metrics",
                severity="critical",
                summary=f"No metric series found for service '{service_id}' in window.",
            )
        )
    if not logs:
        gaps.append(
            EvidenceGap(
                gap_id="GAP-LOGS-MISSING",
                category="missing_logs",
                severity="warning",
                summary=f"No log lines found for service '{service_id}' in window.",
            )
        )
    if not traces:
        gaps.append(
            EvidenceGap(
                gap_id="GAP-TRACES-MISSING",
                category="missing_traces",
                severity="warning",
                summary=f"No trace spans found for service '{service_id}' in window.",
            )
        )

    orphan_spans = detect_orphan_client_spans(traces)
    orphan_ids = {sp.id for sp in orphan_spans}

    # Index by trace_id and x-request-id.
    spans_by_trace: dict[str, list[TraceSpan]] = {}
    spans_by_req_id: dict[str, list[TraceSpan]] = {}
    for sp in traces:
        spans_by_trace.setdefault(sp.trace_id, []).append(sp)
        req_id = _span_request_id(sp)
        if req_id:
            spans_by_req_id.setdefault(req_id, []).append(sp)

    logs_by_trace: dict[str, list[LogLine]] = {}
    logs_by_req_id: dict[str, list[LogLine]] = {}
    for line in logs:
        if line.trace_id:
            logs_by_trace.setdefault(line.trace_id, []).append(line)
        req_id = _log_request_id(line)
        if req_id:
            logs_by_req_id.setdefault(req_id, []).append(line)

    metrics_by_exemplar: dict[str, list[MetricSeries]] = {}
    for m in metrics:
        if m.exemplar_trace_id:
            metrics_by_exemplar.setdefault(m.exemplar_trace_id, []).append(m)

    # Detect broken joins (logs or metric exemplars pointing to missing trace_ids).
    for trace_id, log_group in sorted(logs_by_trace.items()):
        if trace_id not in spans_by_trace:
            gaps.append(
                EvidenceGap(
                    gap_id=f"GAP-TRACE-JOIN-{trace_id}",
                    category="broken_trace_join",
                    severity="warning",
                    summary=(
                        f"Log(s) {[l.id for l in log_group]} reference trace_id='{trace_id}' "
                        "which has no matching trace spans."
                    ),
                )
            )
    for trace_id, metric_group in sorted(metrics_by_exemplar.items()):
        if trace_id not in spans_by_trace:
            gaps.append(
                EvidenceGap(
                    gap_id=f"GAP-EXEMPLAR-JOIN-{trace_id}",
                    category="broken_exemplar_join",
                    severity="warning",
                    summary=(
                        f"Metric exemplar(s) {[m.id for m in metric_group]} reference "
                        f"trace_id='{trace_id}' with no matching trace spans."
                    ),
                )
            )

    groups: list[CorrelatedTraceGroup] = []
    joined_log_ids: set[str] = set()
    joined_span_ids: set[str] = set()

    # 1. Primary join on trace_id.
    all_trace_ids = sorted(set(spans_by_trace) | set(logs_by_trace) | set(metrics_by_exemplar))
    for tid in all_trace_ids:
        t_spans = spans_by_trace.get(tid, [])
        t_logs = logs_by_trace.get(tid, [])
        t_metrics = metrics_by_exemplar.get(tid, [])
        if not t_spans and not t_logs:
            continue
        flags: list[str] = []
        services: list[str] = []
        peers: list[str] = []
        group_orphans: list[str] = []
        for sp in t_spans:
            joined_span_ids.add(sp.id)
            services.append(sp.service)
            peer = sp.attributes.get("peer.service") or sp.attributes.get("server.address")
            if peer:
                peers.append(str(peer))
            flags.extend(_extract_flags_from_str(str(sp.attributes.get("response_flags", ""))))
            if sp.id in orphan_ids:
                group_orphans.append(sp.id)
        for line in t_logs:
            joined_log_ids.add(line.id)
            services.append(line.service)
            flags.extend(_extract_flags_from_str(str(line.attributes.get("response_flags", ""))))
            flags.extend(_extract_flags_from_str(line.message))
            upstream = line.attributes.get("upstream_service") or line.attributes.get("peer.service")
            if upstream:
                peers.append(str(upstream))

        groups.append(
            CorrelatedTraceGroup(
                join_key_type="trace_id",
                join_key=tid,
                span_ids=tuple(sp.id for sp in t_spans),
                log_ids=tuple(l.id for l in t_logs),
                metric_ids=tuple(m.id for m in t_metrics),
                services=tuple(dict.fromkeys(services)),
                peer_services=tuple(dict.fromkeys(peers)),
                response_flags=tuple(dict.fromkeys(flags)),
                orphan_client_span_ids=tuple(group_orphans),
            )
        )

    # 2. Secondary join on x-request-id for logs/spans not yet joined by trace_id.
    for req_id in sorted(set(logs_by_req_id) & set(spans_by_req_id)):
        r_logs = [l for l in logs_by_req_id[req_id] if l.id not in joined_log_ids]
        r_spans = spans_by_req_id[req_id]
        if not r_logs:
            continue
        flags = []
        services = []
        peers = []
        group_orphans = []
        for sp in r_spans:
            services.append(sp.service)
            peer = sp.attributes.get("peer.service") or sp.attributes.get("server.address")
            if peer:
                peers.append(str(peer))
            flags.extend(_extract_flags_from_str(str(sp.attributes.get("response_flags", ""))))
            if sp.id in orphan_ids:
                group_orphans.append(sp.id)
        for line in r_logs:
            joined_log_ids.add(line.id)
            services.append(line.service)
            flags.extend(_extract_flags_from_str(str(line.attributes.get("response_flags", ""))))
            flags.extend(_extract_flags_from_str(line.message))
            upstream = line.attributes.get("upstream_service") or line.attributes.get("peer.service")
            if upstream:
                peers.append(str(upstream))
        groups.append(
            CorrelatedTraceGroup(
                join_key_type="x-request-id",
                join_key=req_id,
                span_ids=tuple(sp.id for sp in r_spans),
                log_ids=tuple(l.id for l in r_logs),
                metric_ids=(),
                services=tuple(dict.fromkeys(services)),
                peer_services=tuple(dict.fromkeys(peers)),
                response_flags=tuple(dict.fromkeys(flags)),
                orphan_client_span_ids=tuple(group_orphans),
            )
        )

    # Collect signals for classification.
    all_flags: list[str] = []
    all_reporters: list[str] = []
    all_statuses: list[int] = []
    involved_services: list[str] = [service_id]
    target_services: list[str] = []
    has_server_5xx = False

    for sp in traces:
        involved_services.append(sp.service)
        peer = sp.attributes.get("peer.service") or sp.attributes.get("server.address")
        if peer:
            target_services.append(str(peer))
            involved_services.append(str(peer))
        all_flags.extend(_extract_flags_from_str(str(sp.attributes.get("response_flags", ""))))
        all_reporters.append(_span_reporter(sp))
        all_statuses.append(sp.status_code)
        if sp.span_kind.upper() == "SERVER" and sp.status_code >= 500:
            has_server_5xx = True

    for line in logs:
        involved_services.append(line.service)
        upstream = line.attributes.get("upstream_service") or line.attributes.get("peer.service")
        if upstream:
            target_services.append(str(upstream))
            involved_services.append(str(upstream))
        all_flags.extend(_extract_flags_from_str(str(line.attributes.get("response_flags", ""))))
        all_flags.extend(_extract_flags_from_str(line.message))
        all_reporters.append(_log_reporter(line))
        if "status_code" in line.attributes:
            try:
                all_statuses.append(int(line.attributes["status_code"]))
            except (TypeError, ValueError):
                pass
        else:
            for code_str in _LOG_STATUS_RE.findall(line.message):
                all_statuses.append(int(code_str))

    supporting_metric_ids: list[str] = []
    signal_metric_names: list[str] = []
    for m in metrics:
        svc = m.labels.get("service")
        if svc:
            involved_services.append(svc)
        if m.value > 0 and (
            "error" in m.name
            or "overflow" in m.name
            or "retry" in m.name
            or "rate_limit" in m.name
            or "timeout" in m.name
            or "eject" in m.name
        ):
            supporting_metric_ids.append(m.id)
            signal_metric_names.append(m.name)
            if svc and svc != service_id:
                target_services.append(svc)

    classification = classify_failure_mode(
        response_flags=all_flags,
        reporters=all_reporters,
        status_codes=all_statuses,
        has_orphan_client_spans=bool(orphan_spans),
        has_server_5xx_spans=has_server_5xx,
        metric_names=signal_metric_names,
        latency_breached=latency_breached,
    )

    if classification.failure_mode == "unknown":
        gaps.append(
            EvidenceGap(
                gap_id="GAP-UNCLASSIFIED-SIGNAL",
                category="unclassified_signal",
                severity="critical",
                summary=classification.rationale,
            )
        )

    return CorrelationResult(
        service_id=service_id,
        classification=classification,
        correlated_groups=tuple(groups),
        orphan_client_span_ids=tuple(sp.id for sp in orphan_spans),
        involved_services=tuple(dict.fromkeys(involved_services)),
        target_services=tuple(dict.fromkeys(target_services)),
        supporting_metric_ids=tuple(supporting_metric_ids),
        supporting_log_ids=tuple(l.id for l in logs),
        supporting_trace_ids=tuple(dict.fromkeys(sp.trace_id for sp in traces)),
        evidence_gaps=tuple(gaps),
    )
