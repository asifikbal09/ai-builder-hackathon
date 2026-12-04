"""Observe stage orchestration service (R1, R8).

Bridges Postgres SloConfig + Telemetry port adapters to pure-domain observe/burn_rate evaluators.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions.errors import NotFoundError
from app.domain.burn_rate import (
    DEFAULT_BURN_TIERS,
    BudgetingMethod,
    BurnTierSpec,
    WindowAssumption,
    bucket_observations_by_minute,
    evaluate_burn_rate,
)
from app.domain.observe import (
    ExclusionPolicy,
    evaluate_latency_sli,
    evaluate_per_merchant_sli,
    evaluate_sli_from_metrics,
    evaluate_sli_from_requests,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter
from app.modules.catalog.models import SloConfig


async def get_slo_config_or_404(session: AsyncSession, service_id: str) -> SloConfig:
    """Load a service's live SloConfig + burn tiers from Postgres or raise 404."""
    stmt = (
        select(SloConfig)
        .options(selectinload(SloConfig.burn_tiers))
        .where(SloConfig.service_id == service_id)
    )
    slo = (await session.execute(stmt)).scalar_one_or_none()
    if slo is None:
        raise NotFoundError("SLO config for service", service_id)
    return slo


def slo_burn_tiers(slo: SloConfig) -> tuple[BurnTierSpec, ...]:
    if not slo.burn_tiers:
        return DEFAULT_BURN_TIERS
    return tuple(
        BurnTierSpec(
            tier=t.tier,
            long_window_minutes=t.long_window_minutes,
            short_window_minutes=t.short_window_minutes,
            burn_rate_threshold=float(t.burn_rate_threshold),
        )
        for t in sorted(slo.burn_tiers, key=lambda x: x.tier)
    )


async def run_observe_evaluation(
    adapter: FixtureTelemetryAdapter,
    slo: SloConfig,
    *,
    service_id: str,
    window_assumption: WindowAssumption = "observed_only",
    include_raw: bool = False,
    raw_limit: int = 50,
) -> dict[str, Any]:
    """Run the full R1/R8 Observe stage against an adapter using live SloConfig."""
    now = datetime.now(UTC)
    window_start = adapter.window_start or (now - timedelta(days=3))
    window_end = adapter.window_end or now

    requests = await adapter.query_requests(service_id, window_start, window_end)
    metrics = await adapter.query_metrics(service_id, window_start, window_end)
    logs = await adapter.query_logs(service_id, window_start, window_end)
    traces = await adapter.query_traces(service_id, window_start, window_end)
    changes = await adapter.list_changes(None, window_start, window_end)

    policy = ExclusionPolicy(
        exclude_canary=bool(slo.exclude_canary),
        exclude_mesh_rejected=bool(slo.exclude_mesh_rejected),
        exclude_retries=bool(slo.exclude_retries),
    )
    low_traffic_min = int(slo.low_traffic_min_requests)
    objective = float(slo.objective)
    window_days = int(slo.window_days)
    budgeting_method: BudgetingMethod = (
        "timeslices" if slo.budgeting_method == "timeslices" else "occurrences"
    )
    tiers = slo_burn_tiers(slo)

    sli_requests = evaluate_sli_from_requests(
        requests, policy, low_traffic_min_requests=low_traffic_min
    )
    sli_metrics = evaluate_sli_from_metrics(
        metrics, policy, low_traffic_min_requests=low_traffic_min
    )
    latency_sli = evaluate_latency_sli(
        requests,
        policy,
        threshold_ms=float(slo.latency_p99_threshold_ms or 500),
        low_traffic_min_requests=low_traffic_min,
    )
    per_merchant = evaluate_per_merchant_sli(requests, policy)

    minute_buckets = bucket_observations_by_minute(requests, policy)
    burn_rate = evaluate_burn_rate(
        minute_buckets,
        objective=objective,
        window_days=window_days,
        tiers=tiers,
        budgeting_method=budgeting_method,
        window_assumption=window_assumption,
        low_traffic_min_requests=low_traffic_min,
    )

    result: dict[str, Any] = {
        "scenario_id": adapter.scenario_id,
        "service_id": service_id,
        "window": {
            "start": window_start.isoformat(),
            "end": window_end.isoformat(),
        },
        "slo_applied": {
            "objective": objective,
            "window_days": window_days,
            "latency_p99_threshold_ms": slo.latency_p99_threshold_ms,
            "exclude_canary": policy.exclude_canary,
            "exclude_mesh_rejected": policy.exclude_mesh_rejected,
            "exclude_retries": policy.exclude_retries,
            "budgeting_method": budgeting_method,
            "low_traffic_min_requests": low_traffic_min,
        },
        "sli_from_requests": asdict(sli_requests),
        "sli_from_metrics": asdict(sli_metrics),
        "latency_sli": asdict(latency_sli),
        "per_merchant_sli": {m: asdict(ev) for m, ev in per_merchant.items()},
        "burn_rate": asdict(burn_rate),
        "telemetry_counts": {
            "request_observations": len(requests),
            "metric_series": len(metrics),
            "log_lines": len(logs),
            "trace_spans": len(traces),
            "config_revisions": len(changes),
        },
    }

    if include_raw:
        cap = max(0, raw_limit)
        result["raw"] = {
            "request_observations": [asdict(r) for r in requests[:cap]],
            "metric_series": [asdict(m) for m in metrics[:cap]],
            "log_lines": [asdict(line) for line in logs[:cap]],
            "trace_spans": [asdict(sp) for sp in traces[:cap]],
            "config_revisions": [asdict(c) for c in changes[:cap]],
        }

    return result
