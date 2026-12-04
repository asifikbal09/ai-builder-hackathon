"""Tests for Step 7: Live Telemetry Adapters, Platform Self-Observability & HA (R7, R13, R17)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.core.observability import evaluate_platform_self_alerts
from app.db.session import get_session
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.integrations.telemetry.live import (
    LiveTelemetryAdapter,
    build_telemetry_adapter,
    parse_loki_streams,
    parse_prometheus_matrix,
    parse_tempo_trace,
)
from app.main import app

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def test_live_prometheus_loki_tempo_acl_parsers() -> None:
    t0 = datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 3, 2, 5, tzinfo=UTC)

    prom = parse_prometheus_matrix(
        {
            "data": {
                "result": [
                    {
                        "metric": {
                            "__name__": "http_requests_errors_total",
                            "destination_service_name": "payments-api",
                            "response_code": "503",
                        },
                        "values": [[1796263200, "42"]],
                    }
                ]
            }
        },
        window_start=t0,
        window_end=t1,
    )
    assert len(prom) == 1
    assert prom[0].name == "http_requests_errors_total"
    assert prom[0].labels["service"] == "payments-api"
    assert prom[0].labels["status"] == "503"
    assert prom[0].value == 42.0

    loki = parse_loki_streams(
        {
            "data": {
                "result": [
                    {
                        "stream": {"service": "payments-api", "level": "error"},
                        "values": [
                            [
                                "1796263200000000000",
                                '{"msg":"503 UO","trace_id":"tr-live-1","x-request-id":"req-1"}',
                            ]
                        ],
                    }
                ]
            }
        }
    )
    assert len(loki) == 1
    assert loki[0].trace_id == "tr-live-1"
    assert loki[0].request_id == "req-1"

    tempo = parse_tempo_trace(
        {
            "batches": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": "payments-api"}}]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "tr-live-1",
                                    "spanId": "sp-1",
                                    "kind": "SPAN_KIND_CLIENT",
                                    "attributes": [
                                        {"key": "http.status_code", "value": {"intValue": 503}},
                                        {"key": "net.peer.name", "value": {"stringValue": "ledger-service"}},
                                        {"key": "response_flags", "value": {"stringValue": "UO"}},
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    )
    assert len(tempo) == 1
    assert tempo[0].span_kind == "CLIENT"
    assert tempo[0].status_code == 503
    assert tempo[0].attributes["server.address"] == "ledger-service"
    assert tempo[0].attributes["http.response.status_code"] == 503


def test_build_telemetry_adapter_config_swap() -> None:
    live = build_telemetry_adapter(Settings(TELEMETRY_ADAPTER="live"))
    assert isinstance(live, LiveTelemetryAdapter)

    fix = build_telemetry_adapter(
        Settings(TELEMETRY_ADAPTER="fixture", FIXTURES_DIR=str(FIXTURES_DIR)),
        scenario_id="A",
    )
    assert isinstance(fix, FixtureTelemetryAdapter)


def test_three_platform_self_alerts_trigger_correctly() -> None:
    clean = evaluate_platform_self_alerts(
        api_error_rate=0.0, outbox_pending=0, outbox_failed=0, guardrail_block_total=0
    )
    assert len(clean) == 3
    assert all(not a["firing"] for a in clean)

    firing = evaluate_platform_self_alerts(
        api_error_rate=0.12, outbox_pending=25, outbox_failed=1, guardrail_block_total=7
    )
    assert all(a["firing"] for a in firing)
    assert {a["name"] for a in firing} == {
        "ChaBaganApiErrorRateHigh",
        "ChaBaganOutboxBacklogOrFailures",
        "ChaBaganGuardrailSpike",
    }


class _CountResult:
    def __init__(self, scalar: int = 0, rows: list | None = None) -> None:
        self._scalar = scalar
        self._rows = rows or []

    def scalar_one(self) -> int:
        return self._scalar

    def all(self) -> list:
        return self._rows


class _MetricsSessionDouble:
    async def execute(self, stmt: object) -> _CountResult:
        text = str(stmt)
        if "GROUP BY" in text:
            return _CountResult(rows=[("flag_injection", 2)])
        return _CountResult(scalar=1)


async def test_metrics_endpoint_instance_header_and_self_alerts_api() -> None:
    app.dependency_overrides[get_session] = lambda: _MetricsSessionDouble()
    app.dependency_overrides[get_settings] = lambda: Settings(INSTANCE_ID="api-2")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.headers["x-instance-id"] == "api-2"
            assert h.json()["instance_id"] == "api-2"

            m = await client.get("/metrics")
            assert m.status_code == 200
            assert 'cha_bagan_api_up{instance="api-2"} 1' in m.text
            assert 'cha_bagan_guardrail_blocks_total{decision="flag_injection"} 2' in m.text

            sa = await client.get("/api/v1/ops/self-alerts")
            assert sa.status_code == 200
            body = sa.json()
            assert body["instance_id"] == "api-2"
            assert len(body["alerts"]) == 3
            assert body["any_firing"] is True  # outbox_failed == 1 triggers alert
    finally:
        app.dependency_overrides.clear()
