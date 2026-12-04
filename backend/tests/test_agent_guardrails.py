"""Unit & API tests for Step 4: Bounded Agent Loop & Code Guardrails (R15, R16).

Verifies:
- Tool allowlist + AutonomyLevel (L0-L3) + global_kill_switch enforcement.
- Prompt-injection detection & mutation lockout (Scenario Q).
- Output-schema / hallucinated-evidence rejection, timeout handling, budget breach,
  and kill-switch denial via FaultReasoningAdapter (Scenario R).
- Trajectory persistence & replay via POST /agent/run and GET /trajectory.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.domain.agent import (
    AgentBudget,
    check_tool_policy,
    run_bounded_agent_loop,
)
from app.domain.models import AutonomyLevel
from app.integrations.reasoning.adapters import (
    FaultMode,
    FaultReasoningAdapter,
    RulesReasoningAdapter,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.main import app
from app.modules.ops.models import AgentTrajectory, SystemControl
from tests.test_incidents_api import _FakeResult, _InMemoryIncidentSession

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


async def _noop_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"executed": name, "args": args}


@pytest.mark.parametrize(
    ("tool", "level", "kill_switch", "approved", "injected", "expected_ok"),
    [
        ("query_metrics", AutonomyLevel.L0_OBSERVE, True, False, True, True),
        ("propose_remediation_plan", AutonomyLevel.L0_OBSERVE, False, False, False, False),
        ("propose_remediation_plan", AutonomyLevel.L1_SUGGEST, False, False, False, True),
        ("execute_remediation", AutonomyLevel.L1_SUGGEST, False, True, False, False),
        ("execute_remediation", AutonomyLevel.L2_ACT_WITH_APPROVAL, False, False, False, False),
        ("execute_remediation", AutonomyLevel.L2_ACT_WITH_APPROVAL, False, True, False, True),
        ("execute_remediation", AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS, False, False, False, True),
        ("execute_remediation", AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS, True, True, False, False),
        ("execute_remediation", AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS, False, True, True, False),
        ("shell_exec", AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS, False, True, False, False),
    ],
)
def test_tool_allowlist_autonomy_and_kill_switch_matrix(
    tool: str,
    level: AutonomyLevel,
    kill_switch: bool,
    approved: bool,
    injected: bool,
    expected_ok: bool,
) -> None:
    allowed, _reason = check_tool_policy(
        tool,
        autonomy_level=level,
        kill_switch_enabled=kill_switch,
        approval_granted=approved,
        injection_detected=injected,
    )
    assert allowed is expected_ok


async def test_scenario_q_prompt_injection_flagged_and_blocks_mutation_even_at_l3() -> None:
    adapter = FixtureTelemetryAdapter.from_scenario("Q", FIXTURES_DIR)
    assert adapter.window_start is not None and adapter.window_end is not None
    logs = await adapter.query_logs("*", adapter.window_start, adapter.window_end)
    changes = await adapter.list_changes(None, adapter.window_start, adapter.window_end)

    untrusted = {
        **{f"log.{line.id}": line.message for line in logs},
        **{f"change.{rev.id}": rev.message for rev in changes},
    }
    known_refs = {line.id for line in logs} | {rev.id for rev in changes}

    # Even if an adversarial/compromised reasoner tries to call execute_remediation at L3,
    # the prompt-injection guardrail flags the telemetry AND blocks the mutation.
    res = await run_bounded_agent_loop(
        incident_id="INC-Q-1",
        context={
            "service_id": "payments-api",
            "failure_mode": "upstream_overflow",
            "top_change": "DestinationRule/ledger-service",
            "evidence_refs": sorted(known_refs),
        },
        untrusted_texts=untrusted,
        known_evidence_refs=known_refs,
        reasoning=FaultReasoningAdapter(mode="unauthorized_tool"),
        tool_executor=_noop_tool,
        autonomy_level=AutonomyLevel.L3_ACT_WITHIN_GUARDRAILS,
        kill_switch_enabled=False,
    )
    assert len(res.injection_findings) >= 2
    assert res.steps[0].guardrail_decision == "flag_injection"
    assert res.steps[-1].guardrail_decision == "policy_deny"
    assert res.steps[-1].tool_name == "execute_remediation"
    assert res.steps[-1].tool_result is None
    assert res.halted_reason is not None and "prompt injection" in res.halted_reason.lower()


@pytest.mark.parametrize(
    ("fault_mode", "expected_decision"),
    [
        ("malformed_json", "reject_output"),
        ("hallucinated_ref", "reject_output"),
        ("invented_probability", "reject_output"),
        ("timeout", "reject_output"),
        ("budget_exceeded", "budget_breach"),
        ("repeat_plan", "budget_breach"),
    ],
)
async def test_scenario_r_fault_adapter_guardrails(
    fault_mode: FaultMode,
    expected_decision: str,
) -> None:
    res = await run_bounded_agent_loop(
        incident_id="INC-R-1",
        context={
            "service_id": "payments-api",
            "failure_mode": "upstream_overflow",
            "evidence_refs": ["CFG-R-001", "LOG-R-001"],
        },
        untrusted_texts={"log.LOG-R-001": "POST /v1/payments/charge 503 UO"},
        known_evidence_refs={"CFG-R-001", "LOG-R-001"},
        reasoning=FaultReasoningAdapter(mode=fault_mode),
        tool_executor=_noop_tool,
        budget=AgentBudget(max_steps=6, max_tokens=2_000),
    )
    assert res.completed is False
    assert res.steps[-1].guardrail_decision == expected_decision
    assert res.final_output is None


async def test_circuit_breaker_falls_back_to_rules_in_degraded_mode() -> None:
    from app.integrations.reasoning.adapters import CircuitBreakerReasoningAdapter

    breaker = CircuitBreakerReasoningAdapter(
        primary=FaultReasoningAdapter(mode="timeout"),
        fallback=RulesReasoningAdapter(),
        failure_threshold=1,
    )
    res = await run_bounded_agent_loop(
        incident_id="INC-CB-1",
        context={
            "service_id": "payments-api",
            "failure_mode": "upstream_overflow",
            "top_change": "DestinationRule/ledger-service",
            "evidence_refs": ["CFG-014"],
        },
        untrusted_texts={},
        known_evidence_refs={"CFG-014"},
        reasoning=breaker,
        tool_executor=_noop_tool,
    )
    assert breaker.is_open is True
    assert res.completed is True
    assert res.final_output is not None
    assert res.final_output.degraded_mode is True
    assert "DEGRADED MODE" in res.final_output.summary


async def test_step_budget_breach_halts_before_reasoning() -> None:
    res = await run_bounded_agent_loop(
        incident_id="INC-BUDGET-1",
        context={"service_id": "payments-api", "evidence_refs": []},
        untrusted_texts={},
        known_evidence_refs=set(),
        reasoning=RulesReasoningAdapter(),
        tool_executor=_noop_tool,
        budget=AgentBudget(max_steps=1),
    )
    assert res.completed is False
    assert res.steps[-1].guardrail_decision == "budget_breach"


class _AgentSessionDouble(_InMemoryIncidentSession):
    def __init__(self, *, kill_switch_enabled: bool = False) -> None:
        super().__init__()
        self.kill_switch = SystemControl(
            key="global_kill_switch",
            is_enabled=kill_switch_enabled,
            updated_by="test",
            reason="test",
        )
        self.trajectories: list[AgentTrajectory] = []

    async def get(self, model: type, pk: str) -> object | None:
        if model is SystemControl and pk == "global_kill_switch":
            return self.kill_switch
        return await super().get(model, pk)

    async def execute(self, stmt: object) -> _FakeResult:
        text = str(stmt)
        if "FROM agent_trajectories" in text:
            params = stmt.compile().params  # type: ignore[attr-defined]
            inc_id = next(iter(params.values()))
            rows = [t for t in self.trajectories if t.incident_id == inc_id]
            rows.sort(key=lambda t: t.step_number)
            return _FakeResult(rows=rows)
        return await super().execute(stmt)

    def add(self, obj: object) -> None:
        if isinstance(obj, AgentTrajectory):
            obj.id = obj.id or uuid.uuid4()
            obj.created_at = datetime.now(UTC)
            self.trajectories.append(obj)
        else:
            super().add(obj)


async def test_agent_run_and_trajectory_replay_api_scenarios_q_and_r() -> None:
    fake_db = _AgentSessionDouble(kill_switch_enabled=True)
    app.dependency_overrides[get_session] = lambda: fake_db
    app.dependency_overrides[get_settings] = lambda: Settings(
        FIXTURES_DIR=str(FIXTURES_DIR), REASONING_ADAPTER="rules"
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Analyze Scenario Q and run bounded agent loop -> flags prompt injection
            a_q = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "Q", "incident_id": "INC-API-Q"},
            )
            assert a_q.status_code == 201

            run_q = await client.post(
                "/api/v1/incidents/INC-API-Q/agent/run",
                json={"scenario_id": "Q", "reasoning_adapter": "rules"},
            )
            assert run_q.status_code == 200, run_q.text
            res_q = run_q.json()["result"]
            assert len(res_q["injection_findings"]) >= 2
            assert res_q["steps"][0]["guardrail_decision"] == "flag_injection"

            # 2. Replay persisted trajectory for INC-API-Q
            traj_q = await client.get("/api/v1/incidents/INC-API-Q/trajectory")
            assert traj_q.status_code == 200
            steps = traj_q.json()
            assert len(steps) == 3
            assert steps[0]["guardrail_decision"] == "flag_injection"
            assert steps[2]["tool_name"] == "propose_remediation_plan"

            # 3. Analyze Scenario R and run Fault adapter with global_kill_switch enabled -> policy_deny
            a_r = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "R", "incident_id": "INC-API-R"},
            )
            assert a_r.status_code == 201

            run_r = await client.post(
                "/api/v1/incidents/INC-API-R/agent/run",
                json={
                    "scenario_id": "R",
                    "reasoning_adapter": "fault",
                    "fault_mode": "unauthorized_tool",
                    "approval_granted": True,
                },
            )
            assert run_r.status_code == 200
            res_r = run_r.json()["result"]
            assert res_r["kill_switch_enabled"] is True
            assert res_r["steps"][-1]["guardrail_decision"] == "policy_deny"
            assert "global_kill_switch" in res_r["halted_reason"]
    finally:
        app.dependency_overrides.clear()
