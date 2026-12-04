"""Unit & API tests for Step 6: Learn — Calibration, Correction Reuse & PIR Export (R14)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.domain.learn import (
    CorrectionRecord,
    IncidentSummaryRecord,
    compute_calibration_metrics,
    match_operator_correction_hints,
)
from app.main import app
from app.modules.ops.models import AgentTrajectory, HistoryEvent, OperatorCorrection
from tests.test_incidents_api import _FakeResult
from tests.test_remediation import _RemediationSessionDouble

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def test_calibration_metrics_precision_abstention_and_guardrails() -> None:
    incidents = [
        IncidentSummaryRecord("INC-1", "payments-api", "RESOLVED", "SEV-1", "confirmed", "upstream_overflow"),
        IncidentSummaryRecord("INC-2", "payments-api", "RESOLVED", "SEV-2", "confirmed", "retry_limit_exceeded"),
        IncidentSummaryRecord("INC-3", "payments-api", "ATTRIBUTED", "SEV-1", "corrected", "no_healthy_upstream"),
        IncidentSummaryRecord("INC-4", "payments-api", "NEEDS_REVIEW", "SEV-1", "declined", "genuine_upstream_503"),
    ]
    report = compute_calibration_metrics(
        incidents=incidents,
        guardrail_decisions=["allow", "flag_injection", "policy_deny", "reject_output", "flag_injection"],
        total_corrections=2,
    )
    assert report.total_incidents == 4
    assert report.resolved_incidents == 2
    assert report.abstained_incidents == 1
    assert report.abstention_rate == pytest.approx(0.25)
    # 2 confirmed / (2 confirmed + 1 corrected + 1 declined) = 0.5
    assert report.attribution_precision == pytest.approx(0.5)
    assert report.guardrail_blocks == {
        "flag_injection": 2,
        "reject_output": 1,
        "budget_breach": 0,
        "policy_deny": 1,
    }


def test_operator_correction_hints_ranking() -> None:
    now = datetime.now(UTC)
    records = [
        CorrectionRecord(
            correction_id="c-1",
            incident_id="INC-OLD-1",
            service_id="payments-api",
            correction_type="attribution",
            original_value={"failure_mode": "no_healthy_upstream"},
            corrected_value={
                "mesh_object_id": "DestinationRule/ledger-service",
                "field": "trafficPolicy.outlierDetection.baseEjectionTime",
                "failure_mode": "no_healthy_upstream",
            },
            rationale="Check baseEjectionTime override first on UH spikes.",
            actor="sre@kolapata.example",
            created_at=now,
        ),
        CorrectionRecord(
            correction_id="c-2",
            incident_id="INC-OLD-2",
            service_id="notification-service",
            correction_type="attribution",
            original_value={"failure_mode": "upstream_request_timeout"},
            corrected_value={"failure_mode": "upstream_request_timeout"},
            rationale="Unrelated service.",
            actor="sre@kolapata.example",
            created_at=now,
        ),
    ]
    hints = match_operator_correction_hints(
        records,
        service_id="payments-api",
        failure_mode="no_healthy_upstream",
        mesh_object_id="DestinationRule/ledger-service",
    )
    assert len(hints) == 1
    assert hints[0].correction_id == "c-1"
    assert "same failure_mode" in hints[0].match_reason
    assert hints[0].corrected_field == "trafficPolicy.outlierDetection.baseEjectionTime"


class _LearnSessionDouble(_RemediationSessionDouble):
    def __init__(self) -> None:
        super().__init__()
        self.trajectories: list[AgentTrajectory] = []

    async def execute(self, stmt: object) -> _FakeResult:
        text = str(stmt)
        if "FROM operator_corrections" in text:
            if "WHERE operator_corrections.incident_id =" in text:
                params = stmt.compile().params  # type: ignore[attr-defined]
                inc_id = next(iter(params.values()))
                return _FakeResult(rows=[c for c in self.corrections if c.incident_id == inc_id])
            return _FakeResult(rows=list(self.corrections))
        if "FROM agent_trajectories" in text:
            if "SELECT agent_trajectories.guardrail_decision" in text:
                return _FakeResult(rows=[t.guardrail_decision for t in self.trajectories])
            params = stmt.compile().params  # type: ignore[attr-defined]
            inc_id = next(iter(params.values()))
            return _FakeResult(rows=[t for t in self.trajectories if t.incident_id == inc_id])
        if "FROM history_events" in text:
            params = stmt.compile().params  # type: ignore[attr-defined]
            inc_id = next(iter(params.values()))
            rows = [h for h in self.history if isinstance(h, HistoryEvent) and h.entity_id == inc_id]
            return _FakeResult(rows=rows)
        if "WHERE incidents.id IN" in text:
            return _FakeResult(rows=[(i.id, i.service_id) for i in self.incidents.values()])
        return await super().execute(stmt)

    def add(self, obj: object) -> None:
        now = datetime.now(UTC)
        if isinstance(obj, OperatorCorrection):
            obj.id = obj.id or uuid.uuid4()
            obj.created_at = now
            self.corrections.append(obj)
        elif isinstance(obj, AgentTrajectory):
            obj.id = obj.id or uuid.uuid4()
            obj.created_at = now
            self.trajectories.append(obj)
        elif isinstance(obj, HistoryEvent):
            obj.id = obj.id or uuid.uuid4()
            self.history.append(obj)
        else:
            super().add(obj)


async def test_learn_calibration_hints_and_pir_api() -> None:
    fake_db = _LearnSessionDouble()
    app.dependency_overrides[get_session] = lambda: fake_db
    app.dependency_overrides[get_settings] = lambda: Settings(FIXTURES_DIR=str(FIXTURES_DIR))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Create incident A and confirm attribution
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "A", "incident_id": "INC-LEARN-A"},
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/api/v1/incidents/INC-LEARN-A/attribution",
                    json={"decision": "confirm", "actor": "sre@kolapata.example", "rationale": "Confirmed"},
                )
            ).status_code == 200

            # 2. Create incident J and correct attribution -> records OperatorCorrection
            assert (
                await client.post(
                    "/api/v1/incidents/analyze",
                    json={"scenario_id": "J", "incident_id": "INC-LEARN-J"},
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/api/v1/incidents/INC-LEARN-J/attribution",
                    json={
                        "decision": "correct",
                        "mesh_object_id": "DestinationRule/ledger-service",
                        "field": "trafficPolicy.outlierDetection.baseEjectionTime",
                        "failure_mode": "no_healthy_upstream",
                        "actor": "sre@kolapata.example",
                        "rationale": "Root cause was baseEjectionTime",
                    },
                )
            ).status_code == 200

            # 3. GET /api/v1/learn/calibration
            cal = await client.get("/api/v1/learn/calibration")
            assert cal.status_code == 200
            cal_body = cal.json()
            assert cal_body["calibration"]["total_incidents"] == 2
            assert cal_body["calibration"]["confirmed_attributions"] == 1
            assert cal_body["calibration"]["corrected_attributions"] == 1
            assert cal_body["calibration"]["attribution_precision"] == pytest.approx(0.5)
            assert len(cal_body["operator_corrections"]) == 1

            # 4. GET /api/v1/learn/hints -> reuses correction from INC-LEARN-J
            hints = await client.get(
                "/api/v1/learn/hints",
                params={"service_id": "payments-api", "failure_mode": "no_healthy_upstream"},
            )
            assert hints.status_code == 200
            assert len(hints.json()) == 1
            assert hints.json()[0]["incident_id"] == "INC-LEARN-J"

            # 4b. Analyze a new Scenario J incident -> prior_correction_hints auto-injected in /analyze
            re_j = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "J", "incident_id": "INC-LEARN-J2"},
            )
            assert re_j.status_code == 201
            auto_hints = re_j.json()["prior_correction_hints"]
            assert len(auto_hints) == 1
            assert auto_hints[0]["incident_id"] == "INC-LEARN-J"
            assert auto_hints[0]["corrected_field"] == "trafficPolicy.outlierDetection.baseEjectionTime"

            # 5. GET /api/v1/incidents/INC-LEARN-A/pir (JSON and Markdown)
            pir_json = await client.get("/api/v1/incidents/INC-LEARN-A/pir")
            assert pir_json.status_code == 200
            assert pir_json.json()["incident_id"] == "INC-LEARN-A"
            assert pir_json.json()["root_cause"]["failure_mode"] == "upstream_overflow"
            assert len(pir_json.json()["timeline"]) >= 2

            pir_md = await client.get("/api/v1/incidents/INC-LEARN-A/pir?format=markdown")
            assert pir_md.status_code == 200
            assert "# Post-Incident Review — INC-LEARN-A" in pir_md.text
            assert "## Follow-Up Actions" in pir_md.text
    finally:
        app.dependency_overrides.clear()
