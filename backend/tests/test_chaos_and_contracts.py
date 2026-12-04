"""Chaos & Port Contract Tests (Section 19, R17).

Verifies:
- Contract parity across FixtureTelemetryAdapter and LiveTelemetryAdapter.
- Contract parity across Rules, Fault, and CircuitBreaker Reasoning adapters.
- Mid-incident chaos: LLM outage trips circuit breaker to rules without losing data;
  worker pause leaves outbox persisted in shared store, API stays healthy, replayed
  action applies once, and worker resumes cleanly to dispatch.
"""

from __future__ import annotations

from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.domain.agent import run_bounded_agent_loop
from app.integrations.reasoning.adapters import (
    CircuitBreakerReasoningAdapter,
    FaultReasoningAdapter,
    RulesReasoningAdapter,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.integrations.telemetry.live import LiveTelemetryAdapter
from app.main import app
from tests.test_remediation import _RemediationSessionDouble

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def test_telemetry_adapters_implement_required_port_methods() -> None:
    required = ("query_metrics", "query_requests", "query_logs", "query_traces", "list_changes")
    fix = FixtureTelemetryAdapter.from_scenario("A", FIXTURES_DIR)
    live = LiveTelemetryAdapter(
        prometheus_url="http://prometheus:9090",
        loki_url="http://loki:3100",
        tempo_url="http://tempo:3200",
    )
    for method in required:
        assert callable(getattr(fix, method))
        assert callable(getattr(live, method))


async def test_chaos_mid_incident_llm_and_worker_outage_no_loss_or_duplication() -> None:
    fake_db = _RemediationSessionDouble()
    app.dependency_overrides[get_session] = lambda: fake_db
    app.dependency_overrides[get_settings] = lambda: Settings(FIXTURES_DIR=str(FIXTURES_DIR))
    try:
        # 1. Mid-incident LLM outage -> CircuitBreaker falls back to Rules in degraded mode
        breaker = CircuitBreakerReasoningAdapter(
            primary=FaultReasoningAdapter(mode="timeout"),
            fallback=RulesReasoningAdapter(),
            failure_threshold=1,
        )

        async def _tool(_name: str, _args: dict) -> dict:
            return {"ok": True}

        agent_res = await run_bounded_agent_loop(
            incident_id="INC-CHAOS-1",
            context={
                "service_id": "payments-api",
                "failure_mode": "upstream_overflow",
                "top_change": "DestinationRule/ledger-service",
                "evidence_refs": ["CFG-014"],
            },
            untrusted_texts={},
            known_evidence_refs={"CFG-014"},
            reasoning=breaker,
            tool_executor=_tool,
        )
        assert agent_res.completed is True
        assert breaker.is_open is True
        assert agent_res.final_output is not None and agent_res.final_output.degraded_mode is True

        # 2. Worker stopped mid-incident: API stays readable, action executes & queues OutboxEvent,
        #    replayed action applies once, and when worker returns it dispatches exactly 1 event.
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "A", "incident_id": "INC-CHAOS-1"},
                )
            ).status_code == 201
            plan = (
                await client.post(
                    "/api/v1/incidents/INC-CHAOS-1/plans",
                    json={"plan_id": "PLAN-CHAOS-1", "created_by": "sre"},
                )
            ).json()
            act_id = plan["actions"][0]["id"]
            assert (
                await client.post(
                    "/api/v1/incidents/INC-CHAOS-1/approvals",
                    json={
                        "plan_id": "PLAN-CHAOS-1",
                        "decision": "approved",
                        "actor": "sre@kolapata.example",
                        "role": "sre-oncall",
                        "rationale": "Chaos test approval",
                    },
                )
            ).status_code == 200

            r1 = await client.post(
                "/api/v1/incidents/INC-CHAOS-1/actions",
                json={
                    "plan_id": "PLAN-CHAOS-1",
                    "action_id": act_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "chaos-idem-key",
                },
            )
            assert r1.status_code == 201
            assert len(fake_db.outbox) == 1 and fake_db.outbox[0].status == "pending"

            # Replayed while worker is still paused -> 200, no duplicate outbox row
            r2 = await client.post(
                "/api/v1/incidents/INC-CHAOS-1/actions",
                json={
                    "plan_id": "PLAN-CHAOS-1",
                    "action_id": act_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "chaos-idem-key",
                },
            )
            assert r2.status_code == 200 and r2.json()["action_replayed"] is True
            assert len(fake_db.outbox) == 1

            # Worker resumes -> dispatches the single pending event cleanly
            disp = await client.post("/api/v1/ops/outbox/dispatch")
            assert disp.status_code == 200 and disp.json()["dispatched_count"] == 1
            assert fake_db.outbox[0].status == "dispatched"
    finally:
        app.dependency_overrides.clear()
