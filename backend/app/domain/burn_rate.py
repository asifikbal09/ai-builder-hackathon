"""Pure-domain 4-tier multi-window burn rate engine (R1, R8).

Zero framework, database, HTTP, or adapter imports (enforced by test_architecture.py).
Covers:
- 4-tier multi-window burn rate ladder (14.4x, 6x, 3x, 1x) with ANDed long+short windows
- 72h 1-minute counter evaluation, Prometheus counter-reset handling, and scrape-gap no-data alerts
- Occurrences vs. Timeslices budgeting strategies
- Explicit short-fixture long-window assumption (Errata #5: observed_only vs. clean_prior)
- OpenSLO v1 and Prometheus alerting rule export
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from app.domain.models import RequestObservation
from app.domain.observe import ExclusionPolicy, build_exclusion_rules

BudgetingMethod = Literal["occurrences", "timeslices"]
WindowAssumption = Literal["observed_only", "clean_prior"]

_SUCCESS_OUTCOMES = frozenset({"success", "ok", "200", "2xx"})


@dataclass(frozen=True)
class BurnTierSpec:
    """Configuration for a single multi-window burn-rate tier."""

    tier: int
    long_window_minutes: int
    short_window_minutes: int
    burn_rate_threshold: float


DEFAULT_BURN_TIERS: tuple[BurnTierSpec, ...] = (
    BurnTierSpec(tier=1, long_window_minutes=60, short_window_minutes=5, burn_rate_threshold=14.4),
    BurnTierSpec(tier=2, long_window_minutes=360, short_window_minutes=30, burn_rate_threshold=6.0),
    BurnTierSpec(tier=3, long_window_minutes=1440, short_window_minutes=120, burn_rate_threshold=3.0),
    BurnTierSpec(tier=4, long_window_minutes=4320, short_window_minutes=360, burn_rate_threshold=1.0),
)


@dataclass(frozen=True)
class MinuteCounter:
    """One 1-minute bucket of user-visible request counts (already post-exclusion)."""

    minute_start: datetime
    total_requests: float
    failed_requests: float


@dataclass(frozen=True)
class ScrapeGap:
    """Contiguous missing interval in 1-minute counter telemetry."""

    start: datetime
    end: datetime
    missing_minutes: int


@dataclass(frozen=True)
class TierBurnResult:
    """Evaluation of a single burn-rate tier with both windows and single-window comparison."""

    tier: int
    long_window_minutes: int
    short_window_minutes: int
    threshold: float
    long_error_rate: float | None
    short_error_rate: float | None
    long_burn_rate: float | None
    short_burn_rate: float | None
    firing: bool
    short_window_only_firing: bool


@dataclass(frozen=True)
class BurnRateEvaluation:
    """Complete multi-window burn rate, error budget, and scrape-gap result."""

    objective: float
    window_days: int
    budgeting_method: BudgetingMethod
    window_assumption: WindowAssumption
    observed_minutes: int
    total_requests: float
    failed_requests: float
    error_budget_consumed_ratio: float
    error_budget_remaining_ratio: float
    tiers: tuple[TierBurnResult, ...]
    highest_firing_tier: int | None
    is_burning: bool
    low_traffic_guard_triggered: bool
    no_data_alert: bool
    scrape_gaps: tuple[ScrapeGap, ...]


def normalize_cumulative_counters(samples: list[MinuteCounter]) -> list[MinuteCounter]:
    """Convert cumulative Prometheus counters into per-minute deltas, handling counter resets.

    When a counter resets (curr < prev), the reset sample's value is taken as the delta
    rather than producing a negative number.
    """
    if not samples:
        return []
    ordered = sorted(samples, key=lambda s: s.minute_start)
    deltas: list[MinuteCounter] = []
    prev_total: float | None = None
    prev_failed: float | None = None

    for sample in ordered:
        if prev_total is None or prev_failed is None:
            d_total = max(sample.total_requests, 0.0)
            d_failed = max(sample.failed_requests, 0.0)
        else:
            d_total = (
                sample.total_requests - prev_total
                if sample.total_requests >= prev_total
                else max(sample.total_requests, 0.0)
            )
            d_failed = (
                sample.failed_requests - prev_failed
                if sample.failed_requests >= prev_failed
                else max(sample.failed_requests, 0.0)
            )
        prev_total = sample.total_requests
        prev_failed = sample.failed_requests
        deltas.append(
            MinuteCounter(
                minute_start=sample.minute_start,
                total_requests=d_total,
                failed_requests=min(d_failed, d_total),
            )
        )
    return deltas


def bucket_observations_by_minute(
    observations: list[RequestObservation],
    policy: ExclusionPolicy | None = None,
) -> list[MinuteCounter]:
    """Aggregate RequestObservations into 1-minute MinuteCounters after applying exclusions."""
    active_rules = build_exclusion_rules(policy or ExclusionPolicy())
    totals: dict[datetime, float] = {}
    fails: dict[datetime, float] = {}

    for obs in observations:
        if any(rule.matches(obs) for rule in active_rules):
            continue
        bucket = obs.timestamp.replace(second=0, microsecond=0)
        totals[bucket] = totals.get(bucket, 0.0) + 1.0
        if obs.outcome.strip().lower() not in _SUCCESS_OUTCOMES:
            fails[bucket] = fails.get(bucket, 0.0) + 1.0
        else:
            fails.setdefault(bucket, 0.0)

    return [
        MinuteCounter(minute_start=ts, total_requests=totals[ts], failed_requests=fails[ts])
        for ts in sorted(totals)
    ]


def detect_scrape_gaps(
    buckets: list[MinuteCounter],
    *,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    min_gap_minutes: int = 2,
) -> tuple[ScrapeGap, ...]:
    """Detect contiguous missing 1-minute intervals >= min_gap_minutes."""
    if not buckets:
        if window_start is not None and window_end is not None and window_end > window_start:
            missing = max(1, int((window_end - window_start).total_seconds() // 60))
            if missing >= min_gap_minutes:
                return (ScrapeGap(start=window_start, end=window_end, missing_minutes=missing),)
        return ()

    present = {b.minute_start.replace(second=0, microsecond=0) for b in buckets}
    start = (window_start or min(present)).replace(second=0, microsecond=0)
    end = (window_end or max(present)).replace(second=0, microsecond=0)

    gaps: list[ScrapeGap] = []
    gap_start: datetime | None = None
    gap_count = 0
    cursor = start
    step = timedelta(minutes=1)

    while cursor <= end:
        if cursor not in present:
            if gap_start is None:
                gap_start = cursor
            gap_count += 1
        elif gap_start is not None:
            if gap_count >= min_gap_minutes:
                gaps.append(
                    ScrapeGap(
                        start=gap_start,
                        end=cursor - step,
                        missing_minutes=gap_count,
                    )
                )
            gap_start = None
            gap_count = 0
        cursor += step

    if gap_start is not None and gap_count >= min_gap_minutes:
        gaps.append(ScrapeGap(start=gap_start, end=end, missing_minutes=gap_count))

    return tuple(gaps)


def _window_error_rate(
    ordered: list[MinuteCounter],
    *,
    as_of: datetime,
    window_minutes: int,
    objective: float,
    budgeting_method: BudgetingMethod,
    window_assumption: WindowAssumption,
) -> tuple[float | None, float]:
    """Compute (error_rate, total_requests) over the trailing window_minutes ending at as_of."""
    cutoff = as_of - timedelta(minutes=window_minutes)
    in_window = [b for b in ordered if cutoff < b.minute_start <= as_of]
    if not in_window:
        return None, 0.0

    observed_total = sum(b.total_requests for b in in_window)
    observed_failed = sum(b.failed_requests for b in in_window)
    observed_mins = len(in_window)

    if budgeting_method == "timeslices":
        allowed = 1.0 - objective
        active = [b for b in in_window if b.total_requests > 0]
        if not active:
            return None, 0.0
        bad_slices = sum(1 for b in active if (b.failed_requests / b.total_requests) > allowed)
        denom_slices = (
            max(len(active), window_minutes) if window_assumption == "clean_prior" else len(active)
        )
        return bad_slices / denom_slices, observed_total

    # Occurrences budgeting
    if observed_total <= 0:
        return None, 0.0

    if window_assumption == "clean_prior" and observed_mins < window_minutes:
        avg_per_min = observed_total / observed_mins
        padded_total = observed_total + avg_per_min * (window_minutes - observed_mins)
        return observed_failed / padded_total, padded_total

    return observed_failed / observed_total, observed_total


def evaluate_burn_rate(
    buckets: list[MinuteCounter],
    *,
    objective: float = 0.999,
    window_days: int = 30,
    tiers: tuple[BurnTierSpec, ...] | list[BurnTierSpec] = DEFAULT_BURN_TIERS,
    budgeting_method: BudgetingMethod = "occurrences",
    window_assumption: WindowAssumption = "observed_only",
    low_traffic_min_requests: int = 100,
    as_of: datetime | None = None,
    expected_start: datetime | None = None,
    min_gap_minutes: int = 2,
) -> BurnRateEvaluation:
    """Evaluate 4-tier multi-window burn rates, error budget consumption, and scrape gaps."""
    if not (0.0 < objective < 1.0):
        raise ValueError(f"objective must be between 0 and 1, got {objective}")
    if window_days <= 0:
        raise ValueError(f"window_days must be positive, got {window_days}")

    ordered = sorted(buckets, key=lambda b: b.minute_start)
    allowed_error_rate = 1.0 - objective

    if not ordered:
        gaps = detect_scrape_gaps(
            [], window_start=expected_start, window_end=as_of, min_gap_minutes=min_gap_minutes
        )
        empty_tiers = tuple(
            TierBurnResult(
                tier=t.tier,
                long_window_minutes=t.long_window_minutes,
                short_window_minutes=t.short_window_minutes,
                threshold=t.burn_rate_threshold,
                long_error_rate=None,
                short_error_rate=None,
                long_burn_rate=None,
                short_burn_rate=None,
                firing=False,
                short_window_only_firing=False,
            )
            for t in sorted(tiers, key=lambda x: x.tier)
        )
        return BurnRateEvaluation(
            objective=objective,
            window_days=window_days,
            budgeting_method=budgeting_method,
            window_assumption=window_assumption,
            observed_minutes=0,
            total_requests=0.0,
            failed_requests=0.0,
            error_budget_consumed_ratio=0.0,
            error_budget_remaining_ratio=1.0,
            tiers=empty_tiers,
            highest_firing_tier=None,
            is_burning=False,
            low_traffic_guard_triggered=True,
            no_data_alert=True,
            scrape_gaps=gaps,
        )

    eval_end = as_of or ordered[-1].minute_start
    gaps = detect_scrape_gaps(
        ordered,
        window_start=expected_start or ordered[0].minute_start,
        window_end=eval_end,
        min_gap_minutes=min_gap_minutes,
    )

    total_reqs = sum(b.total_requests for b in ordered)
    failed_reqs = sum(b.failed_requests for b in ordered)
    observed_minutes = len(ordered)
    low_traffic = total_reqs < low_traffic_min_requests

    # Budget consumed over the observed period relative to the full window_days budget.
    if total_reqs > 0:
        overall_err_rate = failed_reqs / total_reqs
        overall_burn = overall_err_rate / allowed_error_rate
        budget_window_minutes = window_days * 24 * 60
        consumed_ratio = (observed_minutes / budget_window_minutes) * overall_burn
    else:
        consumed_ratio = 0.0
    remaining_ratio = max(0.0, 1.0 - consumed_ratio)

    tier_results: list[TierBurnResult] = []
    for spec in sorted(tiers, key=lambda x: x.tier):
        long_err, _ = _window_error_rate(
            ordered,
            as_of=eval_end,
            window_minutes=spec.long_window_minutes,
            objective=objective,
            budgeting_method=budgeting_method,
            window_assumption=window_assumption,
        )
        short_err, _ = _window_error_rate(
            ordered,
            as_of=eval_end,
            window_minutes=spec.short_window_minutes,
            objective=objective,
            budgeting_method=budgeting_method,
            window_assumption=window_assumption,
        )
        long_burn = (long_err / allowed_error_rate) if long_err is not None else None
        short_burn = (short_err / allowed_error_rate) if short_err is not None else None

        short_only_firing = (
            not low_traffic
            and short_burn is not None
            and short_burn >= spec.burn_rate_threshold
        )
        both_firing = (
            short_only_firing
            and long_burn is not None
            and long_burn >= spec.burn_rate_threshold
        )
        tier_results.append(
            TierBurnResult(
                tier=spec.tier,
                long_window_minutes=spec.long_window_minutes,
                short_window_minutes=spec.short_window_minutes,
                threshold=spec.burn_rate_threshold,
                long_error_rate=long_err,
                short_error_rate=short_err,
                long_burn_rate=long_burn,
                short_burn_rate=short_burn,
                firing=both_firing,
                short_window_only_firing=short_only_firing,
            )
        )

    firing_tiers = [r.tier for r in tier_results if r.firing]
    highest = min(firing_tiers) if firing_tiers else None

    return BurnRateEvaluation(
        objective=objective,
        window_days=window_days,
        budgeting_method=budgeting_method,
        window_assumption=window_assumption,
        observed_minutes=observed_minutes,
        total_requests=total_reqs,
        failed_requests=failed_reqs,
        error_budget_consumed_ratio=consumed_ratio,
        error_budget_remaining_ratio=remaining_ratio,
        tiers=tuple(tier_results),
        highest_firing_tier=highest,
        is_burning=highest is not None,
        low_traffic_guard_triggered=low_traffic,
        no_data_alert=len(gaps) > 0,
        scrape_gaps=gaps,
    )


def export_openslo(
    service_id: str,
    *,
    objective: float = 0.999,
    window_days: int = 30,
    budgeting_method: BudgetingMethod = "occurrences",
    tiers: tuple[BurnTierSpec, ...] | list[BurnTierSpec] = DEFAULT_BURN_TIERS,
) -> dict[str, Any]:
    """Export an OpenSLO v1 specification dict from live SLO configuration (R8)."""
    return {
        "apiVersion": "openslo/v1",
        "kind": "SLO",
        "metadata": {
            "name": f"{service_id}-availability",
            "displayName": f"{service_id} Edge Availability SLO",
        },
        "spec": {
            "service": service_id,
            "budgetingMethod": "Occurrences" if budgeting_method == "occurrences" else "Timeslices",
            "timeWindow": [{"duration": f"{window_days}d", "isRolling": True}],
            "objectives": [
                {
                    "displayName": "Edge user-visible availability",
                    "target": objective,
                }
            ],
            "alertPolicies": [
                {
                    "name": f"{service_id}-burn-tier-{t.tier}",
                    "severity": "page" if t.tier <= 2 else "ticket",
                    "condition": {
                        "kind": "burnrate",
                        "op": "gte",
                        "threshold": t.burn_rate_threshold,
                        "lookbackWindow": f"{t.long_window_minutes}m",
                        "alertAfter": f"{t.short_window_minutes}m",
                    },
                }
                for t in sorted(tiers, key=lambda x: x.tier)
            ],
        },
    }


def export_prometheus_rules(
    service_id: str,
    *,
    objective: float = 0.999,
    tiers: tuple[BurnTierSpec, ...] | list[BurnTierSpec] = DEFAULT_BURN_TIERS,
) -> dict[str, Any]:
    """Export Prometheus multi-window burn-rate & no-data alerting rules (R8)."""
    budget = round(1.0 - objective, 8)
    rules: list[dict[str, Any]] = []

    for t in sorted(tiers, key=lambda x: x.tier):
        threshold_rate = round(t.burn_rate_threshold * budget, 8)
        long_w = f"{t.long_window_minutes}m"
        short_w = f"{t.short_window_minutes}m"
        expr = (
            f'(sum(rate(http_requests_errors_total{{service="{service_id}",rollout!="canary",status!="429"}}[{long_w}])) '
            f'/ sum(rate(http_requests_total{{service="{service_id}",rollout!="canary"}}[{long_w}])) >= {threshold_rate}) '
            f'and '
            f'(sum(rate(http_requests_errors_total{{service="{service_id}",rollout!="canary",status!="429"}}[{short_w}])) '
            f'/ sum(rate(http_requests_total{{service="{service_id}",rollout!="canary"}}[{short_w}])) >= {threshold_rate})'
        )
        rules.append(
            {
                "alert": f"SLOBurnRateTier{t.tier}_{service_id.replace('-', '_')}",
                "expr": expr,
                "labels": {
                    "service": service_id,
                    "tier": str(t.tier),
                    "severity": "page" if t.tier <= 2 else "ticket",
                },
                "annotations": {
                    "summary": f"{service_id} burning error budget at >= {t.burn_rate_threshold}x ({long_w}/{short_w})",
                },
            }
        )

    rules.append(
        {
            "alert": f"SLOScrapeGapNoData_{service_id.replace('-', '_')}",
            "expr": f'absent(http_requests_total{{service="{service_id}"}})',
            "for": "2m",
            "labels": {"service": service_id, "severity": "warning"},
            "annotations": {"summary": f"Telemetry scrape gap / no data for {service_id}"},
        }
    )

    return {
        "groups": [
            {
                "name": f"cha-bagan-slo-{service_id}",
                "rules": rules,
            }
        ]
    }
