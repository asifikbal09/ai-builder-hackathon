"""HTTP endpoints for Stage 1 Observe (R1, R8)."""

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.exceptions.errors import NotFoundError
from app.db.session import SessionDep
from app.domain.burn_rate import (
    BudgetingMethod,
    WindowAssumption,
    export_openslo,
    export_prometheus_rules,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.modules.observe.service import (
    get_slo_config_or_404,
    run_observe_evaluation,
    slo_burn_tiers,
)

router = APIRouter(tags=["observe"])
SettingsDep = Annotated[Settings, Depends(get_settings)]


class ScenarioEvaluateRequest(BaseModel):
    service_id: str = Field(default="payments-api", min_length=1, max_length=64)
    window_assumption: WindowAssumption = "observed_only"
    prefer_corrected: bool = False
    include_raw: bool = False
    raw_limit: int = Field(default=50, ge=0, le=500)
    fixture: dict[str, Any] | None = None


def _load_adapter(
    scenario_id: str,
    fixtures_dir: str,
    *,
    prefer_corrected: bool = False,
    inline_fixture: dict[str, Any] | None = None,
) -> FixtureTelemetryAdapter:
    if inline_fixture is not None:
        return FixtureTelemetryAdapter.from_dict(inline_fixture, scenario_id=scenario_id)
    try:
        return FixtureTelemetryAdapter.from_scenario(
            scenario_id, Path(fixtures_dir), prefer_corrected=prefer_corrected
        )
    except FileNotFoundError as exc:
        raise NotFoundError("Scenario fixture", scenario_id) from exc


@router.get("/observations")
async def get_observations(
    session: SessionDep,
    cfg: SettingsDep,
    scenario_id: Annotated[str, Query(min_length=1)],
    service_id: Annotated[str, Query(min_length=1)] = "payments-api",
    window_assumption: Annotated[WindowAssumption, Query()] = "observed_only",
    prefer_corrected: Annotated[bool, Query()] = False,
    include_raw: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=0, le=500)] = 50,
) -> dict[str, Any]:
    slo = await get_slo_config_or_404(session, service_id)
    adapter = _load_adapter(scenario_id, cfg.FIXTURES_DIR, prefer_corrected=prefer_corrected)
    return await run_observe_evaluation(
        adapter,
        slo,
        service_id=service_id,
        window_assumption=window_assumption,
        include_raw=include_raw,
        raw_limit=limit,
    )


@router.post("/scenarios/{scenario_id}/evaluate")
async def evaluate_scenario(
    scenario_id: str,
    session: SessionDep,
    cfg: SettingsDep,
    body: ScenarioEvaluateRequest | None = None,
) -> dict[str, Any]:
    req = body or ScenarioEvaluateRequest()
    slo = await get_slo_config_or_404(session, req.service_id)
    adapter = _load_adapter(
        scenario_id,
        cfg.FIXTURES_DIR,
        prefer_corrected=req.prefer_corrected,
        inline_fixture=req.fixture,
    )
    return await run_observe_evaluation(
        adapter,
        slo,
        service_id=req.service_id,
        window_assumption=req.window_assumption,
        include_raw=req.include_raw,
        raw_limit=req.raw_limit,
    )


@router.get("/slo/{service_id}/export")
async def export_slo_rules(
    service_id: str,
    session: SessionDep,
    format: Annotated[Literal["openslo", "prometheus"], Query()] = "openslo",
) -> dict[str, Any]:
    slo = await get_slo_config_or_404(session, service_id)
    tiers = slo_burn_tiers(slo)
    objective = float(slo.objective)
    if format == "prometheus":
        return export_prometheus_rules(service_id, objective=objective, tiers=tiers)
    method: BudgetingMethod = (
        "timeslices" if slo.budgeting_method == "timeslices" else "occurrences"
    )
    return export_openslo(
        service_id,
        objective=objective,
        window_days=int(slo.window_days),
        budgeting_method=method,
        tiers=tiers,
    )
