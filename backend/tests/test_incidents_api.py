"""API tests for Step 3 Incidents endpoints (R2, R3, R9, R10)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.main import app
from app.modules.catalog.models import ChangeEvent, Service
from app.modules.incidents.models import Incident, IncidentAttribution, IncidentBlastRadius
from app.modules.ops.models import OperatorCorrection

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


class _FakeResult:
    def __init__(self, scalar: object = None, rows: list | None = None) -> None:
        self._scalar = scalar
        self._rows = rows or []

    def scalar_one_or_none(self) -> object:
        return self._scalar

    def all(self) -> list:
        return list(self._rows)

    def scalars(self) -> _FakeResult:
        return self


class _InMemoryIncidentSession:
    """Minimal AsyncSession double for fast, DB-free Incidents API contract tests."""

    def __init__(self) -> None:
        self.services: dict[str, SimpleNamespace] = {
            "payments-api": SimpleNamespace(id="payments-api", is_edge_path=True),
            "ledger-service": SimpleNamespace(id="ledger-service", is_edge_path=True),
            "fx-rates-service": SimpleNamespace(id="fx-rates-service", is_edge_path=True),
        }
        self.mesh_map = [
            ("DestinationRule/ledger-service", "ledger-service"),
            ("DestinationRule/fx-rates-service", "fx-rates-service"),
            ("DestinationRule/fx-rates-cache", "fx-rates-cache"),
            ("VirtualService/payments-to-ledger", "payments-api"),
        ]
        self.slo = SimpleNamespace(
            service_id="payments-api",
            objective=Decimal("0.99900"),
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
        self.change_events: dict[str, ChangeEvent] = {}
        self.incidents: dict[str, Incident] = {}
        self.corrections: list[OperatorCorrection] = []
        self.history: list[object] = []

    async def get(self, model: type, pk: str) -> object | None:
        if model is Service:
            return self.services.get(pk)
        if model is ChangeEvent:
            return self.change_events.get(pk)
        if model is Incident:
            return self.incidents.get(pk)
        return None

    async def execute(self, stmt: object) -> _FakeResult:
        text = str(stmt)
        if "FROM slo_configs" in text:
            return _FakeResult(scalar=self.slo)
        if "FROM mesh_objects" in text:
            return _FakeResult(rows=self.mesh_map)
        if "FROM services" in text:
            return _FakeResult(rows=list(self.services.keys()))
        if "FROM incidents" in text:
            if "WHERE incidents.id =" in text:
                params = stmt.compile().params  # type: ignore[attr-defined]
                inc_id = next(iter(params.values()))
                return _FakeResult(scalar=self.incidents.get(inc_id))
            return _FakeResult(rows=list(self.incidents.values()))
        return _FakeResult()

    def add(self, obj: object) -> None:
        now = datetime.now(UTC)
        if isinstance(obj, ChangeEvent):
            self.change_events[obj.id] = obj
        elif isinstance(obj, Incident):
            obj.created_at = now
            obj.updated_at = now
            obj.attributions = []
            obj.blast_radius = []
            self.incidents[obj.id] = obj
        elif isinstance(obj, IncidentAttribution):
            obj.id = obj.id or uuid.uuid4()
            obj.created_at = now
            for ev in obj.evidence:
                ev.id = ev.id or uuid.uuid4()
                ev.attribution_id = obj.id
            inc = self.incidents[obj.incident_id]
            inc.attributions.append(obj)
            inc.attributions.sort(key=lambda a: a.rank)
        elif isinstance(obj, IncidentBlastRadius):
            obj.id = obj.id or uuid.uuid4()
            self.incidents[obj.incident_id].blast_radius.append(obj)
        elif isinstance(obj, OperatorCorrection):
            self.corrections.append(obj)
        else:
            self.history.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None


async def test_incidents_analyze_list_get_and_patch() -> None:
    fake_db = _InMemoryIncidentSession()
    app.dependency_overrides[get_session] = lambda: fake_db
    app.dependency_overrides[get_settings] = lambda: Settings(FIXTURES_DIR=str(FIXTURES_DIR))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Analyze Scenario A -> ATTRIBUTED, SEV-1
            resp = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "A", "incident_id": "INC-TEST-A"},
            )
            assert resp.status_code == 201, resp.text
            body = resp.json()
            assert body["incident"]["id"] == "INC-TEST-A"
            assert body["incident"]["status"] == "ATTRIBUTED"
            assert body["incident"]["severity"] == "SEV-1"
            assert body["incident"]["attributions"][0]["change_event_id"] == "CFG-014"
            assert len(body["incident"]["blast_radius"]) >= 1
            assert len(fake_db.history) == 2

            # 2. Analyze Scenario P (blind spot / telemetry gaps) -> NEEDS_REVIEW
            resp_k = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "P", "incident_id": "INC-TEST-P"},
            )
            assert resp_k.status_code == 201, resp_k.text
            assert resp_k.json()["incident"]["status"] == "NEEDS_REVIEW"
            assert resp_k.json()["attribution"]["abstained"] is True

            # 3. GET /api/v1/incidents & GET /api/v1/incidents/{id}
            list_resp = await client.get("/api/v1/incidents")
            assert list_resp.status_code == 200
            assert len(list_resp.json()) == 2

            get_resp = await client.get("/api/v1/incidents/INC-TEST-A")
            assert get_resp.status_code == 200
            assert get_resp.json()["id"] == "INC-TEST-A"

            # 4. PATCH valid transition: ATTRIBUTED -> PLANNING
            patch_ok = await client.patch(
                "/api/v1/incidents/INC-TEST-A",
                json={"status": "PLANNING", "actor": "op@kolapata.example", "reason": "Begin remediation plan"},
            )
            assert patch_ok.status_code == 200
            assert patch_ok.json()["status"] == "PLANNING"

            # 5. PATCH invalid jump: PLANNING -> RESOLVED -> 409 CLOSURE_REQUIRES_VERIFICATION
            patch_bad = await client.patch(
                "/api/v1/incidents/INC-TEST-A",
                json={"status": "RESOLVED", "actor": "op@kolapata.example", "reason": "Skip verify"},
            )
            assert patch_bad.status_code == 409
            assert patch_bad.json()["error"] == "CLOSURE_REQUIRES_VERIFICATION"

            # 6. Unknown scenario returns 404
            missing = await client.post("/api/v1/incidents/analyze", json={"scenario_id": "ZZZ"})
            assert missing.status_code == 404

            # 7. Operator attribution confirm / decline / correct
            # Decline Scenario A? First create a fresh ATTRIBUTED incident so we test confirm, decline, correct.
            resp_j = await client.post(
                "/api/v1/incidents/analyze",
                json={"scenario_id": "J", "incident_id": "INC-TEST-J"},
            )
            assert resp_j.status_code == 201
            assert resp_j.json()["incident"]["status"] == "ATTRIBUTED"

            # Confirm rank-1 attribution
            conf = await client.post(
                "/api/v1/incidents/INC-TEST-J/attribution",
                json={"decision": "confirm", "actor": "sre@kolapata.example", "rationale": "Verified in Envoy config"},
            )
            assert conf.status_code == 200
            assert conf.json()["attributions"][0]["status"] == "confirmed"

            # Decline -> transitions ATTRIBUTED -> NEEDS_REVIEW & records OperatorCorrection
            decl = await client.post(
                "/api/v1/incidents/INC-TEST-J/attribution",
                json={"decision": "decline", "actor": "sre@kolapata.example", "rationale": "False positive after trace check"},
            )
            assert decl.status_code == 200
            assert decl.json()["status"] == "NEEDS_REVIEW"
            assert decl.json()["attributions"][0]["status"] == "declined"
            assert len(fake_db.corrections) == 1

            # Correct from NEEDS_REVIEW -> transitions back to ATTRIBUTED with rank-1 corrected attribution
            corr = await client.post(
                "/api/v1/incidents/INC-TEST-J/attribution",
                json={
                    "decision": "correct",
                    "mesh_object_id": "DestinationRule/ledger-service",
                    "field": "trafficPolicy.outlierDetection.baseEjectionTime",
                    "failure_mode": "no_healthy_upstream",
                    "actor": "sre@kolapata.example",
                    "rationale": "Actual culprit was baseEjectionTime override",
                },
            )
            assert corr.status_code == 200
            assert corr.json()["status"] == "ATTRIBUTED"
            assert corr.json()["attributions"][0]["status"] == "corrected"
            assert corr.json()["attributions"][0]["field"] == "trafficPolicy.outlierDetection.baseEjectionTime"
            assert len(fake_db.corrections) == 2
    finally:
        app.dependency_overrides.clear()
