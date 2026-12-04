"""Learn REST API endpoints: Calibration, Correction Hints & PIR Export (R14)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse

from app.db.session import SessionDep
from app.modules.learn.service import (
    generate_incident_pir,
    get_calibration_report,
    get_correction_hints,
)

router = APIRouter(tags=["learn"])


@router.get("/learn/calibration")
async def calibration(session: SessionDep) -> dict[str, Any]:
    """Return attribution precision, abstention rate, guardrail counts, and operator corrections."""
    return await get_calibration_report(session)


@router.get("/learn/hints")
async def correction_hints(
    session: SessionDep,
    service_id: str = Query(min_length=1, max_length=64),
    failure_mode: str | None = Query(default=None),
    mesh_object_id: str | None = Query(default=None),
    limit: int = Query(default=5, ge=1, le=20),
) -> list[dict[str, Any]]:
    """Return reusable operator correction hints matching service/failure_mode/target."""
    return await get_correction_hints(
        session,
        service_id=service_id,
        failure_mode=failure_mode,
        mesh_object_id=mesh_object_id,
        limit=limit,
    )


@router.get("/incidents/{incident_id}/pir", response_model=None)
async def incident_pir(
    incident_id: str,
    session: SessionDep,
    format: Literal["json", "markdown"] = Query(default="json"),
) -> dict[str, Any] | PlainTextResponse:
    """Generate a structured JSON or Markdown Post-Incident Review (PIR)."""
    pir, markdown = await generate_incident_pir(session, incident_id)
    if format == "markdown":
        return PlainTextResponse(content=markdown, media_type="text/markdown; charset=utf-8")
    return asdict(pir)
