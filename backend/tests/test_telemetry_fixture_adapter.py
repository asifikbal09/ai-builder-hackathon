"""Contract & Anti-Corruption Layer tests for FixtureTelemetryAdapter (Step 2.1)."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.domain.ports import ChangeEvent, LogQuery, MetricsQuery, TraceQuery
from app.integrations.telemetry import (
    FixtureTelemetryAdapter,
    normalize_metric_labels,
    normalize_span_attributes,
    to_utc,
)

WINDOW_START_BST = "2026-12-03T02:00:00+06:00"
WINDOW_END_BST = "2026-12-03T02:05:00+06:00"
WINDOW_START_UTC = datetime(2026, 12, 2, 20, 0, 0, tzinfo=UTC)
WINDOW_END_UTC = datetime(2026, 12, 2, 20, 5, 0, tzinfo=UTC)


def _sample_compact_fixture() -> dict:
    return {
        "scenario_id": "A",
        "window": {"start": WINDOW_START_BST, "end": WINDOW_END_BST},
        "request_observations": {
            "columns": [
                "timestamp",
                "route",
                "service",
                "outcome",
                "attempt_number",
                "is_canary",
                "mesh_rejected",
                "latency_ms",
            ],
            "rows": [
                [0, "/v1/payments/charge", "payments-api", "success", 1, False, False, 52],
                [60, "/v1/payments/charge", "payments-api", "error", 1, False, False, 14],
                [120, "/v1/payments/charge", "payments-api", "error", 1, True, False, 18],
                [180, "/v1/settlement/run", "settlement-service", "error", 1, False, False, 90],
            ],
        },
        "metric_series": [
            {
                "id": "MET-001",
                "name": "http_requests_total",
                "labels": {"destination_service_name": "payments-api", "response_code": 200},
                "window_start": WINDOW_START_BST,
                "window_end": WINDOW_END_BST,
                "value": 30000,
            },
            {
                "id": "MET-002",
                "name": "upstream_cx_overflow",
                "labels": {"service": "ledger-service", "rollout": "stable"},
                "window_start": WINDOW_START_BST,
                "window_end": WINDOW_END_BST,
                "value": 4260,
            },
        ],
        "log_lines": [
            {
                "id": "LOG-001",
                "timestamp": "2026-12-03T02:01:30+06:00",
                "service": "payments-api",
                "level": "ERROR",
                "message": "upstream overflow UO",
                "trace_id": "tr-001",
            }
        ],
        "trace_spans": [
            {
                "id": "SPN-001",
                "trace_id": "tr-001",
                "span_id": "sp-001",
                "parent_span_id": None,
                "service": "payments-api",
                "span_kind": "CLIENT",
                "status_code": 503,
                "attributes": {
                    "http.status_code": 503,
                    "http.method": "POST",
                    "response_flags": "UO",
                },
            }
        ],
        "config_revisions": [
            {
                "id": "CFG-014",
                "repository": "infra/mesh",
                "path": "destinationrules/ledger-service.yaml",
                "object_kind": "DestinationRule",
                "object_name": "ledger-service",
                "field": "trafficPolicy.connectionPool.tcp.maxConnections",
                "previous_value": "200",
                "current_value": "20",
                "commit_sha": "a41f9c2",
                "author": "farhana.akter@kolapata.example",
                "committed_at": "2026-12-03T02:01:00+06:00",
                "message": "hotfix: cap ledger upstream connections during freeze",
                "is_emergency": False,
            }
        ],
    }


async def test_compact_and_verbose_request_observations_match() -> None:
    compact = _sample_compact_fixture()
    compact_adapter = FixtureTelemetryAdapter.from_dict(compact)

    verbose = dict(compact)
    verbose["request_observations"] = [
        {
            "id": "REQ-00001",
            "timestamp": "2026-12-03T02:00:00+06:00",
            "route": "/v1/payments/charge",
            "service": "payments-api",
            "outcome": "success",
            "attempt_number": 1,
            "is_canary": False,
            "mesh_rejected": False,
            "latency_ms": 52,
        },
        {
            "id": "REQ-00002",
            "timestamp": "2026-12-03T02:01:00+06:00",
            "route": "/v1/payments/charge",
            "service": "payments-api",
            "outcome": "error",
            "attempt_number": 1,
            "is_canary": False,
            "mesh_rejected": False,
            "latency_ms": 14,
        },
        {
            "id": "REQ-00003",
            "timestamp": "2026-12-03T02:02:00+06:00",
            "route": "/v1/payments/charge",
            "service": "payments-api",
            "outcome": "error",
            "attempt_number": 1,
            "is_canary": True,
            "mesh_rejected": False,
            "latency_ms": 18,
        },
        {
            "id": "REQ-00004",
            "timestamp": "2026-12-03T02:03:00+06:00",
            "route": "/v1/settlement/run",
            "service": "settlement-service",
            "outcome": "error",
            "attempt_number": 1,
            "is_canary": False,
            "mesh_rejected": False,
            "latency_ms": 90,
        },
    ]
    verbose_adapter = FixtureTelemetryAdapter.from_dict(verbose)

    compact_rows = await compact_adapter.query_requests("*", WINDOW_START_UTC, WINDOW_END_UTC)
    verbose_rows = await verbose_adapter.query_requests("*", WINDOW_START_UTC, WINDOW_END_UTC)

    assert compact_rows == verbose_rows
    assert compact_rows[0].id == "REQ-00001"
    assert compact_rows[0].timestamp == WINDOW_START_UTC
    assert compact_rows[1].timestamp == datetime(2026, 12, 2, 20, 1, 0, tzinfo=UTC)


async def test_port_queries_filter_by_service_target_and_window() -> None:
    adapter = FixtureTelemetryAdapter.from_dict(_sample_compact_fixture())

    # Static protocol compatibility check via typing helper bindings
    metrics_port: MetricsQuery = adapter
    log_port: LogQuery = adapter
    trace_port: TraceQuery = adapter
    change_port: ChangeEvent = adapter

    reqs = await metrics_port.query_requests("payments-api", WINDOW_START_UTC, WINDOW_END_UTC)
    assert [r.id for r in reqs] == ["REQ-00001", "REQ-00002", "REQ-00003"]

    # Narrow time window excludes REQ-00003 (at +120s)
    narrow_end = datetime(2026, 12, 2, 20, 1, 30, tzinfo=UTC)
    narrow_reqs = await metrics_port.query_requests("payments-api", WINDOW_START_UTC, narrow_end)
    assert [r.id for r in narrow_reqs] == ["REQ-00001", "REQ-00002"]

    # Metric label ACL normalized destination_service_name -> service and response_code -> status
    mets = await metrics_port.query_metrics("payments-api", WINDOW_START_UTC, WINDOW_END_UTC)
    assert len(mets) == 1
    assert mets[0].labels["service"] == "payments-api"
    assert mets[0].labels["status"] == "200"

    logs = await log_port.query_logs("payments-api", WINDOW_START_UTC, WINDOW_END_UTC)
    assert len(logs) == 1
    assert logs[0].trace_id == "tr-001"

    # Span ACL normalized http.status_code -> http.response.status_code
    spans = await trace_port.query_traces("payments-api", WINDOW_START_UTC, WINDOW_END_UTC)
    assert len(spans) == 1
    assert spans[0].attributes["http.response.status_code"] == 503
    assert spans[0].attributes["http.request.method"] == "POST"
    assert spans[0].attributes["response_flags"] == "UO"

    changes = await change_port.list_changes(
        "DestinationRule/ledger-service", WINDOW_START_UTC, WINDOW_END_UTC
    )
    assert len(changes) == 1
    assert changes[0].commit_sha == "a41f9c2"
    assert await change_port.list_changes("DestinationRule/unknown", WINDOW_START_UTC, WINDOW_END_UTC) == []


def test_acl_rejects_naive_timestamps_and_preserves_canonical_keys() -> None:
    with pytest.raises(ValueError, match="explicit UTC offset"):
        to_utc("2026-12-03T02:00:00")

    with pytest.raises(ValueError, match="window_start"):
        to_utc(15)

    attrs = normalize_span_attributes(
        {"http.response.status_code": 503, "http.status_code": 500}
    )
    assert attrs["http.response.status_code"] == 503

    labels = normalize_metric_labels(
        {"service": "fx-rates-service", "destination_service_name": "fx-rates-cache"}
    )
    assert labels["service"] == "fx-rates-service"


def test_scenario_resolution_and_missing_scenario_refusal(tmp_path: Path) -> None:
    fixture = _sample_compact_fixture()
    (tmp_path / "scenario-A.compact.json").write_text(json.dumps(fixture), encoding="utf-8")

    corrected_dir = tmp_path / "corrected"
    corrected_dir.mkdir()
    corrected_fixture = _sample_compact_fixture()
    corrected_fixture["scenario_id"] = "A-corrected"
    (corrected_dir / "scenario-A.compact.json").write_text(
        json.dumps(corrected_fixture), encoding="utf-8"
    )

    base = FixtureTelemetryAdapter.from_scenario("A", tmp_path)
    assert base.scenario_id == "A"

    corr = FixtureTelemetryAdapter.from_scenario("A", tmp_path, prefer_corrected=True)
    assert corr.scenario_id == "A-corrected"

    with pytest.raises(FileNotFoundError):
        FixtureTelemetryAdapter.from_scenario("UNKNOWN-999", tmp_path)
