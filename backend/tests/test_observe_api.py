"""API tests for Step 2.4 Observe endpoints (R1, R8)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.main import app


class _FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value


class _FakeSession:
    def __init__(self, slo: object) -> None:
        self._slo = slo

    async def execute(self, _stmt: object) -> _FakeResult:
        return _FakeResult(self._slo)


def _make_slo(objective: str = "0.99900") -> SimpleNamespace:
    return SimpleNamespace(
        service_id="payments-api",
        objective=Decimal(objective),
        window_days=30,
        latency_p99_threshold_ms=500,
        exclude_canary=True,
        exclude_mesh_rejected=True,
        exclude_retries=True,
        budgeting_method="occurrences",
        low_traffic_min_requests=100,
        burn_tiers=[
            SimpleNamespace(tier=1, long_window_minutes=60, short_window_minutes=5, burn_rate_threshold=Decimal("14.40")),
            SimpleNamespace(tier=2, long_window_minutes=360, short_window_minutes=30, burn_rate_threshold=Decimal("6.00")),
            SimpleNamespace(tier=3, long_window_minutes=1440, short_window_minutes=120, burn_rate_threshold=Decimal("3.00")),
            SimpleNamespace(tier=4, long_window_minutes=4320, short_window_minutes=360, burn_rate_threshold=Decimal("1.00")),
        ],
    )


def _scenario_a_inline() -> dict:
    # 1,000 requests over 5 min: 142 errors (14.2%)
    rows = [
        [(i % 5) * 60, "/v1/payments/charge", "payments-api", "error" if i < 142 else "success", 1, False, False, 50]
        for i in range(1_000)
    ]
    return {
        "scenario_id": "A",
        "window": {
            "start": "2026-12-03T02:00:00+06:00",
            "end": "2026-12-03T02:05:00+06:00",
        },
        "request_observations": {
            "columns": [
                "timestamp", "route", "service", "outcome",
                "attempt_number", "is_canary", "mesh_rejected", "latency_ms",
            ],
            "rows": rows,
        },
        "metric_series": [
            {
                "id": "M1",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": "2026-12-03T02:00:00+06:00",
                "window_end": "2026-12-03T02:05:00+06:00",
                "value": 1000,
            },
            {
                "id": "M2",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": "2026-12-03T02:00:00+06:00",
                "window_end": "2026-12-03T02:05:00+06:00",
                "value": 142,
            },
        ],
    }


def _scenario_b_inline() -> dict:
    # 1,000 requests: 142 canary errors + 858 healthy stable
    rows = [
        [(i % 5) * 60, "/v1/payments/charge", "payments-api", "error" if i < 142 else "success", 1, i < 142, False, 40]
        for i in range(1_000)
    ]
    return {
        "scenario_id": "B",
        "window": {
            "start": "2026-12-03T02:00:00+06:00",
            "end": "2026-12-03T02:05:00+06:00",
        },
        "request_observations": {
            "columns": [
                "timestamp", "route", "service", "outcome",
                "attempt_number", "is_canary", "mesh_rejected", "latency_ms",
            ],
            "rows": rows,
        },
    }


async def test_evaluate_scenario_and_recompute_on_slo_change() -> None:
    slo = _make_slo("0.99900")

    async def _override_session():
        yield _FakeSession(slo)

    app.dependency_overrides[get_session] = _override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/scenarios/A/evaluate",
                json={"service_id": "payments-api", "fixture": _scenario_a_inline()},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["sli_from_requests"]["error_rate"] == pytest.approx(0.142, abs=1e-6)
            assert data["sli_from_metrics"]["error_rate"] == pytest.approx(0.142, abs=1e-6)
            assert data["burn_rate"]["highest_firing_tier"] == 1

            # Judge changes SLO objective from 99.9% -> 99% without re-ingesting telemetry
            slo.objective = Decimal("0.99000")
            resp2 = await client.post(
                "/api/v1/scenarios/A/evaluate",
                json={"service_id": "payments-api", "fixture": _scenario_a_inline()},
            )
            assert resp2.status_code == 200
            data2 = resp2.json()
            assert data2["burn_rate"]["tiers"][0]["long_burn_rate"] == pytest.approx(14.2, abs=1e-6)
            assert data2["burn_rate"]["tiers"][0]["firing"] is False
            assert data2["burn_rate"]["highest_firing_tier"] == 2
    finally:
        app.dependency_overrides.clear()


async def test_get_observations_from_fixtures_dir_and_404_on_unknown(tmp_path: Path) -> None:
    (tmp_path / "scenario-B.compact.json").write_text(
        json.dumps(_scenario_b_inline()), encoding="utf-8"
    )
    slo = _make_slo("0.99900")

    async def _override_session():
        yield _FakeSession(slo)

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_settings] = lambda: Settings(FIXTURES_DIR=str(tmp_path))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(
                "/api/v1/observations",
                params={"scenario_id": "B", "service_id": "payments-api", "include_raw": "true", "limit": 2},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["sli_from_requests"]["error_rate"] == pytest.approx(0.0)
            assert body["sli_from_requests"]["raw_error_rate"] == pytest.approx(0.142, abs=1e-6)
            assert len(body["raw"]["request_observations"]) == 2

            missing = await client.get("/api/v1/observations", params={"scenario_id": "DOES-NOT-EXIST"})
            assert missing.status_code == 404
            assert missing.json()["error"] == "NOT_FOUND"
    finally:
        app.dependency_overrides.clear()


async def test_slo_export_openslo_and_prometheus() -> None:
    slo = _make_slo("0.99900")

    async def _override_session():
        yield _FakeSession(slo)

    app.dependency_overrides[get_session] = _override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_oslo = await client.get("/api/v1/slo/payments-api/export", params={"format": "openslo"})
            assert r_oslo.status_code == 200
            assert r_oslo.json()["apiVersion"] == "openslo/v1"
            assert len(r_oslo.json()["spec"]["alertPolicies"]) == 4

            r_prom = await client.get("/api/v1/slo/payments-api/export", params={"format": "prometheus"})
            assert r_prom.status_code == 200
            assert len(r_prom.json()["groups"][0]["rules"]) == 5
    finally:
        app.dependency_overrides.clear()
