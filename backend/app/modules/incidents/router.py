"""Incidents REST API endpoints (R2, R3, R9, R10)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.exceptions.errors import NotFoundError
from app.db.session import SessionDep
from app.domain.burn_rate import WindowAssumption
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.modules.incidents.schemas import AttributionDecisionRequest, IncidentPatch, IncidentRead
from app.modules.incidents.service import (
    analyze_and_persist_incident,
    decide_incident_attribution,
    get_incident_or_404,
    list_incidents,
    patch_incident,
)

router = APIRouter(tags=["incidents"])
SettingsDep = Annotated[Settings, Depends(get_settings)]


class AnalyzeScenarioRequest(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=64)
    service_id: str = Field(default="payments-api", min_length=1, max_length=64)
    incident_id: str | None = Field(default=None, max_length=64)
    window_assumption: WindowAssumption = "observed_only"
    prefer_corrected: bool = False
    actor: str = Field(default="cha-bagan-correlator", min_length=1, max_length=128)


@router.post("/incidents/analyze", status_code=201)
async def analyze_scenario_incident(
    body: AnalyzeScenarioRequest,
    settings: SettingsDep,
    session: SessionDep,
) -> dict[str, Any]:
    """Run Observe -> Correlate -> Attribute -> Blast Radius for a scenario and persist the incident."""
    try:
        adapter = FixtureTelemetryAdapter.from_scenario(
            body.scenario_id,
            Path(settings.FIXTURES_DIR),
            prefer_corrected=body.prefer_corrected,
        )
    except FileNotFoundError as exc:
        raise NotFoundError("Scenario fixture", body.scenario_id) from exc

    result = await analyze_and_persist_incident(
        session,
        adapter,
        service_id=body.service_id,
        incident_id=body.incident_id,
        window_assumption=body.window_assumption,
        actor=body.actor,
    )
    return {
        "incident": IncidentRead.model_validate(result["incident"]).model_dump(mode="json"),
        "correlation": result["correlation"],
        "attribution": result["attribution"],
    }


@router.get("/incidents", response_model=list[IncidentRead])
async def get_incidents(
    session: SessionDep,
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    service_id: str | None = Query(default=None),
) -> list[IncidentRead]:
    rows = await list_incidents(session, status=status, severity=severity, service_id=service_id)
    return [IncidentRead.model_validate(r) for r in rows]


@router.get("/incidents/{incident_id}", response_model=IncidentRead)
async def get_incident(
    incident_id: str,
    session: SessionDep,
) -> IncidentRead:
    row = await get_incident_or_404(session, incident_id)
    return IncidentRead.model_validate(row)


@router.patch("/incidents/{incident_id}", response_model=IncidentRead)
async def update_incident(
    incident_id: str,
    body: IncidentPatch,
    session: SessionDep,
) -> IncidentRead:
    row = await patch_incident(session, incident_id, body)
    return IncidentRead.model_validate(row)


@router.post("/incidents/{incident_id}/attribution", response_model=IncidentRead)
async def decide_attribution(
    incident_id: str,
    body: AttributionDecisionRequest,
    session: SessionDep,
) -> IncidentRead:
    row = await decide_incident_attribution(session, incident_id, body)
    return IncidentRead.model_validate(row)
