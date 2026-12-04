"""Unit & API tests for Step 5: Recovery Ladder, Safety Chain, GitOps Saga & Verification (R4-R6, R11-R12).

Covers Scenarios F, G, H, M, idempotent replay (200 + action_replayed), Saga compensation,
separate cause_removed vs symptom_resolved verification, and human-only closure.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.domain.models import AutonomyLevel, IdempotencyClass, LadderLevel
from app.domain.remediation import (
    SafetyContext,
    evaluate_recovery_verification,
    run_safety_chain,
)
from app.main import app
from app.modules.catalog.models import MeshObject
from app.modules.ops.models import OutboxEvent, SystemControl
from app.modules.remediation.models import IdempotencyKey, RemediationPlan
from tests.test_incidents_api import _FakeResult, _InMemoryIncidentSession

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


class _RemediationSessionDouble(_InMemoryIncidentSession):
    def __init__(self, *, self_heal: bool = False, kill_switch: bool = False) -> None:
        super().__init__()
        self.kill_switch = SystemControl(
            key="global_kill_switch",
            is_enabled=kill_switch,
            updated_by="test",
            reason="test",
        )
        self.mesh_objects: dict[str, SimpleNamespace] = {
            "DestinationRule/ledger-service": SimpleNamespace(
                id="DestinationRule/ledger-service",
                service_id="ledger-service",
                self_heal_enabled=self_heal,
            ),
        }
        self.plans: dict[str, RemediationPlan] = {}
        self.idempotency_keys: dict[str, IdempotencyKey] = {}
        self.outbox: list[OutboxEvent] = []

    async def get(self, model: type, pk: str) -> object | None:
        if model is SystemControl and pk == "global_kill_switch":
            return self.kill_switch
        if model is MeshObject:
            return self.mesh_objects.get(pk)
        if model is IdempotencyKey:
            return self.idempotency_keys.get(pk)
        if model is RemediationPlan:
            return self.plans.get(pk)
        return await super().get(model, pk)

    async def execute(self, stmt: object) -> _FakeResult:
        text = str(stmt)
        if "FROM remediation_plans" in text:
            params = stmt.compile().params  # type: ignore[attr-defined]
            val = next(iter(params.values()))
            if "WHERE remediation_plans.id =" in text:
                return _FakeResult(scalar=self.plans.get(val))
            rows = [p for p in self.plans.values() if p.incident_id == val]
            return _FakeResult(rows=rows)
        if "FROM outbox_events" in text:
            if "outbox_events.status =" in text:
                pending = [e for e in self.outbox if e.status == "pending"]
                return _FakeResult(rows=pending)
            return _FakeResult(rows=list(self.outbox))
        return await super().execute(stmt)

    def add(self, obj: object) -> None:
        now = datetime.now(UTC)
        if isinstance(obj, RemediationPlan):
            obj.created_at = now
            self.plans[obj.id] = obj
        elif isinstance(obj, IdempotencyKey):
            obj.created_at = now
            self.idempotency_keys[obj.key] = obj
        elif isinstance(obj, OutboxEvent):
            obj.created_at = now
            obj.status = obj.status or "pending"
            obj.attempts = obj.attempts or 0
            self.outbox.append(obj)
        else:
            super().add(obj)


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"kill_switch_enabled": True}, "KILL_SWITCH_ACTIVE"),
        ({"causal_change_is_emergency": True, "approval_state": "pending"}, "EMERGENCY_CHANGE_PROTECTED"),
        ({"target_self_heal_enabled": True, "is_direct_patch": True}, "GITOPS_SELF_HEAL_CONFLICT"),
        (
            {
                "recent_human_author": "alice",
                "recent_human_changed_at": datetime.now(UTC) - timedelta(minutes=5),
                "approval_state": "pending",
            },
            "RECENT_HUMAN_CHANGE",
        ),
        ({"requires_approval": True, "approval_state": "pending"}, "APPROVAL_REQUIRED"),
        (
            {
                "idempotency_class": IdempotencyClass.IRREVERSIBLE,
                "approval_state": "approved",
                "approved_role": "sre-oncall",
            },
            "APPROVAL_REQUIRED",
        ),
    ],
)
def test_safety_chain_guard_precedence(kwargs: dict[str, Any], expected_code: str) -> None:
    base: dict[str, Any] = {
        "incident_status": "AWAITING_APPROVAL",
        "autonomy_level": AutonomyLevel.L2_ACT_WITH_APPROVAL,
        "ladder_level": LadderLevel.ROLL_BACK,
        "idempotency_class": IdempotencyClass.IDEMPOTENT,
        "requires_approval": True,
        "approval_state": "approved",
        "approved_role": "sre-oncall",
        "kill_switch_enabled": False,
        "now_utc": datetime.now(UTC),
    }
    base.update(kwargs)
    decision = run_safety_chain(SafetyContext(**base))
    assert decision.allowed is False
    assert decision.error_code == expected_code


def test_verification_separates_cause_removed_and_symptom_resolved() -> None:
    partial = evaluate_recovery_verification(
        cause_removed=True, symptom_resolved=False, post_sli=0.95, objective=0.999
    )
    assert partial.cause_removed is True
    assert partial.symptom_resolved is False
    assert partial.fully_verified is False

    # Even if caller claims symptom_resolved=True, post_sli < objective overrides to False.
    sli_failed = evaluate_recovery_verification(
        cause_removed=True, symptom_resolved=True, post_sli=0.98, objective=0.999
    )
    assert sli_failed.symptom_resolved is False
    assert sli_failed.fully_verified is False

    ok = evaluate_recovery_verification(
        cause_removed=True, symptom_resolved=True, post_sli=0.9995, objective=0.999
    )
    assert ok.fully_verified is True


async def test_scenarios_f_g_h_m_end_to_end_remediation_lifecycle() -> None:
    fake_db = _RemediationSessionDouble(self_heal=True, kill_switch=False)
    app.dependency_overrides[get_session] = lambda: fake_db
    app.dependency_overrides[get_settings] = lambda: Settings(FIXTURES_DIR=str(FIXTURES_DIR))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # --- Scenario F: Emergency human hotfix protected (409 EMERGENCY_CHANGE_PROTECTED) ---
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "F", "incident_id": "INC-F"},
                )
            ).status_code == 201
            plan_f = (
                await client.post(
                    "/api/v1/incidents/INC-F/plans",
                    json={"plan_id": "PLAN-F", "created_by": "planner"},
                )
            ).json()
            act_f_id = plan_f["actions"][0]["id"]
            refused_f = await client.post(
                "/api/v1/incidents/INC-F/actions",
                json={
                    "plan_id": "PLAN-F",
                    "action_id": act_f_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "agent",
                    "idempotency_key": "idem-f-1",
                },
            )
            assert refused_f.status_code == 409
            assert refused_f.json()["error"] == "EMERGENCY_CHANGE_PROTECTED"

            # --- Scenario G: Self-heal direct patch refused, GitOps revert + Outbox + Plan Edit + Idempotent replay ---
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "G", "incident_id": "INC-G"},
                )
            ).status_code == 201
            plan_h = (
                await client.post(
                    "/api/v1/incidents/INC-G/plans",
                    json={"plan_id": "PLAN-G", "created_by": "planner"},
                )
            ).json()
            act_h_id = plan_h["actions"][0]["id"]

            # Unapproved execution -> 409 APPROVAL_REQUIRED
            unapproved = await client.post(
                "/api/v1/incidents/INC-G/actions",
                json={
                    "plan_id": "PLAN-G",
                    "action_id": act_h_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "agent",
                    "idempotency_key": "idem-h-unapproved",
                },
            )
            assert unapproved.status_code == 409
            assert unapproved.json()["error"] == "APPROVAL_REQUIRED"

            # Approve + Edit plan -> transitions AWAITING_APPROVAL -> EXECUTING & records OperatorCorrection
            appr = await client.post(
                "/api/v1/incidents/INC-G/approvals",
                json={
                    "plan_id": "PLAN-G",
                    "decision": "approved",
                    "actor": "sre@kolapata.example",
                    "role": "sre-oncall",
                    "rationale": "Approved GitOps revert with safe cap=150",
                    "edited_params": {"restore_value": "150", "execution_mode": "gitops_revert"},
                },
            )
            assert appr.status_code == 200
            assert appr.json()["approval_state"] == "approved"
            assert appr.json()["actions"][0]["params"]["restore_value"] == "150"
            assert len(fake_db.corrections) == 1
            assert fake_db.corrections[0].correction_type == "plan"

            # Direct cluster patch against self_heal_enabled=True -> 409 GITOPS_SELF_HEAL_CONFLICT
            direct = await client.post(
                "/api/v1/incidents/INC-G/actions",
                json={
                    "plan_id": "PLAN-G",
                    "action_id": act_h_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "idem-h-direct",
                    "is_direct_patch": True,
                },
            )
            assert direct.status_code == 409
            assert direct.json()["error"] == "GITOPS_SELF_HEAL_CONFLICT"

            # GitOps revert succeeds -> 201 + OutboxEvent + incident -> VERIFYING
            exec_ok = await client.post(
                "/api/v1/incidents/INC-G/actions",
                json={
                    "plan_id": "PLAN-G",
                    "action_id": act_h_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "idem-h-gitops",
                },
            )
            assert exec_ok.status_code == 201, exec_ok.text
            assert exec_ok.json()["execution_state"] == "executed"
            assert exec_ok.json()["incident_status"] == "VERIFYING"
            assert exec_ok.json()["action_replayed"] is False
            assert len(fake_db.outbox) == 1
            assert fake_db.outbox[0].topic == "gitops.remediation"

            # Duplicate idempotency_key -> 200 + action_replayed=True + replay_count=1 (no extra outbox)
            replay = await client.post(
                "/api/v1/incidents/INC-G/actions",
                json={
                    "plan_id": "PLAN-G",
                    "action_id": act_h_id,
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "idem-h-gitops",
                },
            )
            assert replay.status_code == 200
            assert replay.json()["action_replayed"] is True
            assert replay.json()["replay_count"] == 1
            assert len(fake_db.outbox) == 1

            # --- Scenario M: Separate cause_removed vs symptom_resolved & Human-only closure ---
            part_v = await client.post(
                "/api/v1/incidents/INC-G/verification",
                json={
                    "cause_removed": True,
                    "symptom_resolved": False,
                    "post_sli": 0.96,
                    "actor": "sre@kolapata.example",
                    "note": "PR merged, but error rate still elevated",
                },
            )
            assert part_v.status_code == 200
            assert part_v.json()["cause_removed"] is True
            assert part_v.json()["symptom_resolved"] is False
            assert part_v.json()["fully_verified"] is False

            close_unverified = await client.post(
                "/api/v1/incidents/INC-G/closure",
                json={"actor": "sre@kolapata.example", "actor_type": "human", "note": "Premature close"},
            )
            assert close_unverified.status_code == 409
            assert close_unverified.json()["error"] == "CLOSURE_REQUIRES_VERIFICATION"

            full_v = await client.post(
                "/api/v1/incidents/INC-G/verification",
                json={
                    "cause_removed": True,
                    "symptom_resolved": True,
                    "post_sli": 0.9996,
                    "actor": "sre@kolapata.example",
                    "note": "SLI recovered above 99.9%",
                },
            )
            assert full_v.status_code == 200
            assert full_v.json()["fully_verified"] is True

            bot_close = await client.post(
                "/api/v1/incidents/INC-G/closure",
                json={"actor": "cha-bagan-agent", "actor_type": "bot", "note": "Auto close"},
            )
            assert bot_close.status_code == 403
            assert bot_close.json()["error"] == "FORBIDDEN"

            human_close = await client.post(
                "/api/v1/incidents/INC-G/closure",
                json={
                    "actor": "sre@kolapata.example",
                    "actor_type": "human",
                    "note": "Verified recovery and closed",
                    "error_budget_consumed": "0.016500",
                },
            )
            assert human_close.status_code == 200
            assert human_close.json()["status"] == "RESOLVED"
            assert human_close.json()["closed_by"] == "sre@kolapata.example"
            assert human_close.json()["closed_at"] is not None

            # --- Scenario H: Remediation failed -> Saga Compensation + Escalation (no loop) ---
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "H", "incident_id": "INC-H"},
                )
            ).status_code == 201
            plan_m = (
                await client.post(
                    "/api/v1/incidents/INC-H/plans",
                    json={"plan_id": "PLAN-H", "created_by": "planner"},
                )
            ).json()
            await client.post(
                "/api/v1/incidents/INC-H/approvals",
                json={
                    "plan_id": "PLAN-H",
                    "decision": "approved",
                    "actor": "sre@kolapata.example",
                    "role": "sre-oncall",
                    "rationale": "Approve",
                },
            )
            comp = await client.post(
                "/api/v1/incidents/INC-H/actions",
                json={
                    "plan_id": "PLAN-H",
                    "action_id": plan_m["actions"][0]["id"],
                    "action": "roll_back",
                    "target": "DestinationRule/ledger-service",
                    "actor": "sre@kolapata.example",
                    "idempotency_key": "idem-m-fail",
                    "simulate_saga_failure": True,
                },
            )
            assert comp.status_code == 201
            assert comp.json()["execution_state"] == "compensated"
            assert comp.json()["incident_status"] == "ESCALATED"
            assert fake_db.outbox[-1].topic == "gitops.compensation"

            # --- Outbox Dispatcher test ---
            disp = await client.post("/api/v1/ops/outbox/dispatch")
            assert disp.status_code == 200
            assert disp.json()["dispatched_count"] == 2
            assert all(e.status == "dispatched" and e.attempts == 1 for e in fake_db.outbox)
    finally:
        app.dependency_overrides.clear()


async def test_outbox_dispatcher_retries_and_marks_failed_after_max_attempts() -> None:
    import uuid

    from app.modules.ops.outbox_worker import dispatch_pending_outbox_events

    fake_db = _RemediationSessionDouble()
    evt = OutboxEvent(
        id=uuid.uuid4(),
        aggregate_id="INC-FAIL",
        topic="gitops.remediation",
        payload={"target": "DestinationRule/ledger-service"},
        status="pending",
        attempts=0,
    )
    fake_db.add(evt)

    async def _always_fail(_e: OutboxEvent) -> None:
        raise RuntimeError("webhook unreachable")

    r1 = await dispatch_pending_outbox_events(fake_db, deliver=_always_fail, max_attempts=2)  # type: ignore[arg-type]
    assert r1["dispatched_count"] == 0 and r1["failed_count"] == 0
    assert evt.status == "pending" and evt.attempts == 1

    r2 = await dispatch_pending_outbox_events(fake_db, deliver=_always_fail, max_attempts=2)  # type: ignore[arg-type]
    assert r2["failed_count"] == 1
    assert evt.status == "failed" and evt.attempts == 2
