"""Pure-domain SLI computation & configurable Strategy/Specification exclusions (R1, R8).

Zero framework, database, HTTP, or adapter imports (enforced by test_architecture.py).
Supports both the request_observations path and the independent metric_series path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.domain.models import MetricSeries, RequestObservation

# Outcomes considered successful for availability SLI calculation.
_SUCCESS_OUTCOMES = frozenset({"success", "ok", "200", "2xx"})


def _is_success(outcome: str) -> bool:
    return outcome.strip().lower() in _SUCCESS_OUTCOMES


@dataclass(frozen=True)
class ExclusionPolicy:
    """Configuration-driven exclusion flags (mirrors SloConfig without DB coupling)."""

    exclude_canary: bool = True
    exclude_mesh_rejected: bool = True
    exclude_retries: bool = True


class ExclusionRule(Protocol):
    """Specification interface for a single configurable exclusion rule."""

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    def matches(self, obs: RequestObservation) -> bool: ...

    def explain(self, removed_count: int) -> str: ...


@dataclass(frozen=True)
class CanaryExclusionRule:
    name: str = "canary"
    description: str = "rollout = canary"

    def matches(self, obs: RequestObservation) -> bool:
        return obs.is_canary

    def explain(self, removed_count: int) -> str:
        return f"removed {removed_count:,} requests: {self.description}"


@dataclass(frozen=True)
class MeshRejectedExclusionRule:
    name: str = "mesh_rejected"
    description: str = "mesh_rejected = true (429/RL)"

    def matches(self, obs: RequestObservation) -> bool:
        return obs.mesh_rejected

    def explain(self, removed_count: int) -> str:
        return f"removed {removed_count:,} requests: {self.description}"


@dataclass(frozen=True)
class RetryExclusionRule:
    name: str = "retries"
    description: str = "attempt_number > 1 (retry)"

    def matches(self, obs: RequestObservation) -> bool:
        return obs.attempt_number > 1

    def explain(self, removed_count: int) -> str:
        return f"removed {removed_count:,} requests: {self.description}"


def build_exclusion_rules(policy: ExclusionPolicy) -> list[ExclusionRule]:
    """Assemble active Specification rules from configuration."""
    rules: list[ExclusionRule] = []
    if policy.exclude_canary:
        rules.append(CanaryExclusionRule())
    if policy.exclude_mesh_rejected:
        rules.append(MeshRejectedExclusionRule())
    if policy.exclude_retries:
        rules.append(RetryExclusionRule())
    return rules


@dataclass(frozen=True)
class ExclusionReport:
    """Per-rule audit record including counterfactual SLI without this rule."""

    rule: str
    enabled: bool
    removed_count: int
    removed_error_count: int
    explanation: str
    counterfactual_sli: float | None
    counterfactual_error_rate: float | None


@dataclass(frozen=True)
class SliEvaluation:
    """Complete R1/R8 availability SLI evaluation with exclusions & counterfactuals."""

    source: str  # "request_observations" | "metric_series"
    total_requests: int
    successful_requests: int
    failed_requests: int
    sli: float | None
    error_rate: float | None
    raw_total: int
    raw_failed: int
    raw_sli: float | None
    raw_error_rate: float | None
    exclusions: tuple[ExclusionReport, ...]
    low_traffic_guard_triggered: bool
    low_traffic_min_requests: int
    # Errata #9: canary & rate-limited requests are real user failures; report alongside edge SLI.
    canary_total: int = 0
    canary_failed: int = 0
    canary_error_rate: float | None = None
    mesh_rejected_total: int = 0
    shed_rate: float | None = None
    # Scenario D & Errata #4: retry amplification visibility.
    retry_attempts: int = 0
    internal_error_rate: float | None = None
    retry_amplification: float | None = None
    load_amplification: float | None = None


@dataclass(frozen=True)
class RouteLatencySummary:
    route: str
    total_requests: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    within_threshold_ratio: float
    breached: bool


@dataclass(frozen=True)
class LatencySliEvaluation:
    """R8 latency SLI evaluation with per-route p99 breakdown (Scenario N)."""

    threshold_ms: float
    total_requests: int
    good_requests: int
    sli: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    breached: bool
    low_traffic_guard_triggered: bool
    routes: tuple[RouteLatencySummary, ...]


def _ratio(good: int, total: int) -> float | None:
    return (good / total) if total > 0 else None


def _error_rate(failed: int, total: int) -> float | None:
    return (failed / total) if total > 0 else None


def _count_requests(
    observations: list[RequestObservation],
    active_rules: list[ExclusionRule],
) -> tuple[int, int, int]:
    """Return (total, successful, failed) after applying active_rules."""
    total = 0
    failed = 0
    for obs in observations:
        if any(rule.matches(obs) for rule in active_rules):
            continue
        total += 1
        if not _is_success(obs.outcome):
            failed += 1
    return total, total - failed, failed


def evaluate_sli_from_requests(
    observations: list[RequestObservation],
    policy: ExclusionPolicy | None = None,
    *,
    low_traffic_min_requests: int = 100,
) -> SliEvaluation:
    """Compute edge availability SLI from RequestObservation rows with full exclusion audit."""
    cfg = policy or ExclusionPolicy()
    active_rules = build_exclusion_rules(cfg)

    raw_total = len(observations)
    raw_failed = sum(1 for obs in observations if not _is_success(obs.outcome))

    canary_total = sum(1 for obs in observations if obs.is_canary)
    canary_failed = sum(1 for obs in observations if obs.is_canary and not _is_success(obs.outcome))
    mesh_rejected_total = sum(1 for obs in observations if obs.mesh_rejected)
    retry_attempts = sum(1 for obs in observations if obs.attempt_number > 1)

    total, good, failed = _count_requests(observations, active_rules)
    sli = _ratio(good, total)
    err_rate = _error_rate(failed, total)

    reports: list[ExclusionReport] = []
    for rule in active_rules:
        matched_total = sum(1 for obs in observations if rule.matches(obs))
        matched_failed = sum(
            1 for obs in observations if rule.matches(obs) and not _is_success(obs.outcome)
        )
        other_rules = [r for r in active_rules if r.name != rule.name]
        cf_total, cf_good, cf_failed = _count_requests(observations, other_rules)
        reports.append(
            ExclusionReport(
                rule=rule.name,
                enabled=True,
                removed_count=matched_total,
                removed_error_count=matched_failed,
                explanation=rule.explain(matched_total),
                counterfactual_sli=_ratio(cf_good, cf_total),
                counterfactual_error_rate=_error_rate(cf_failed, cf_total),
            )
        )

    # Retry amplification: compare population WITH retries vs WITHOUT retries.
    rules_without_retries = [r for r in active_rules if r.name != "retries"]
    int_total, _, int_failed = _count_requests(observations, rules_without_retries)
    internal_err_rate = _error_rate(int_failed, int_total)

    retry_amp: float | None = None
    if err_rate and err_rate > 0 and internal_err_rate is not None:
        retry_amp = internal_err_rate / err_rate

    load_amp: float | None = None
    non_retry_total = raw_total - retry_attempts
    if non_retry_total > 0:
        load_amp = raw_total / non_retry_total

    return SliEvaluation(
        source="request_observations",
        total_requests=total,
        successful_requests=good,
        failed_requests=failed,
        sli=sli,
        error_rate=err_rate,
        raw_total=raw_total,
        raw_failed=raw_failed,
        raw_sli=_ratio(raw_total - raw_failed, raw_total),
        raw_error_rate=_error_rate(raw_failed, raw_total),
        exclusions=tuple(reports),
        low_traffic_guard_triggered=total < low_traffic_min_requests,
        low_traffic_min_requests=low_traffic_min_requests,
        canary_total=canary_total,
        canary_failed=canary_failed,
        canary_error_rate=_error_rate(canary_failed, canary_total),
        mesh_rejected_total=mesh_rejected_total,
        shed_rate=_error_rate(mesh_rejected_total, raw_total),
        retry_attempts=retry_attempts,
        internal_error_rate=internal_err_rate,
        retry_amplification=retry_amp,
        load_amplification=load_amp,
    )


def _metric_sum(
    series: list[MetricSeries],
    name: str,
    *,
    label_filter: dict[str, str] | None = None,
    exclude_label_keys: tuple[str, ...] = (),
) -> float | None:
    matched = []
    for item in series:
        if item.name != name:
            continue
        if any(k in item.labels for k in exclude_label_keys):
            continue
        if label_filter and any(item.labels.get(k) != v for k, v in label_filter.items()):
            continue
        matched.append(item.value)
    return sum(matched) if matched else None


def evaluate_sli_from_metrics(
    series: list[MetricSeries],
    policy: ExclusionPolicy | None = None,
    *,
    low_traffic_min_requests: int = 100,
) -> SliEvaluation:
    """Compute edge availability SLI directly from MetricSeries (Appendix A.3 metric path)."""
    cfg = policy or ExclusionPolicy()

    # Canary vs stable split (Scenario B)
    canary_total = round(_metric_sum(series, "http_requests_total", label_filter={"rollout": "canary"}) or 0)
    canary_failed = round(_metric_sum(series, "http_requests_errors_total", label_filter={"rollout": "canary"}) or 0)
    stable_total_opt = _metric_sum(series, "http_requests_total", label_filter={"rollout": "stable"})
    if stable_total_opt is None:
        stable_total_opt = _metric_sum(series, "http_requests_total", label_filter={"rollout": "steady"})
    stable_failed_opt = _metric_sum(series, "http_requests_errors_total", label_filter={"rollout": "stable"})
    if stable_failed_opt is None:
        stable_failed_opt = _metric_sum(series, "http_requests_errors_total", label_filter={"rollout": "steady"})

    # Mesh rate-limiter rejections (Scenario C: status=429 or envoy_http_local_rate_limited)
    rl_429 = _metric_sum(series, "http_requests_errors_total", label_filter={"status": "429"})
    rl_envoy = _metric_sum(series, "envoy_http_local_rate_limited")
    mesh_rejected_total = round(rl_429 if rl_429 is not None else (rl_envoy or 0))

    # Retries (Scenario D: upstream_rq_total and upstream_rq_retry)
    upstream_rq_total = _metric_sum(series, "upstream_rq_total")
    upstream_rq_retry = _metric_sum(series, "upstream_rq_retry")
    retry_attempts = round(upstream_rq_retry or 0)

    # Raw totals: prefer unfiltered http_requests_total / http_requests_errors_total if present.
    unfiltered_total = _metric_sum(series, "http_requests_total", exclude_label_keys=("rollout",))
    if unfiltered_total is not None:
        raw_total = round(unfiltered_total)
    elif stable_total_opt is not None:
        raw_total = round(stable_total_opt) + canary_total
    elif upstream_rq_total is not None:
        raw_total = round(upstream_rq_total)
    else:
        raw_total = round(_metric_sum(series, "http_requests_total") or 0)

    unfiltered_failed = _metric_sum(
        series, "http_requests_errors_total", exclude_label_keys=("rollout", "status")
    )
    if unfiltered_failed is not None:
        raw_failed = round(unfiltered_failed)
    elif stable_failed_opt is not None:
        raw_failed = round(stable_failed_opt) + canary_failed
    else:
        raw_failed = round(_metric_sum(series, "http_requests_errors_total") or 0)

    # Retry failed attempts: in Scenario D retries are only issued on failed requests.
    retry_failed = retry_attempts

    def _apply(ex_canary: bool, ex_mesh: bool, ex_retries: bool) -> tuple[int, int]:
        t = raw_total
        f = raw_failed
        if ex_canary:
            t -= canary_total
            f -= canary_failed
        if ex_mesh:
            t -= mesh_rejected_total
            f -= mesh_rejected_total
        if ex_retries:
            # Only subtract retries from totals when raw_total includes them (e.g. upstream_rq_total >= raw_total)
            if upstream_rq_total is not None and raw_total >= round(upstream_rq_total):
                t -= retry_attempts
            f -= retry_failed
        return max(t, 0), max(f, 0)

    total, failed = _apply(cfg.exclude_canary, cfg.exclude_mesh_rejected, cfg.exclude_retries)
    good = max(total - failed, 0)
    sli = _ratio(good, total)
    err_rate = _error_rate(failed, total)

    reports: list[ExclusionReport] = []
    if cfg.exclude_canary:
        cf_t, cf_f = _apply(False, cfg.exclude_mesh_rejected, cfg.exclude_retries)
        reports.append(
            ExclusionReport(
                rule="canary",
                enabled=True,
                removed_count=canary_total,
                removed_error_count=canary_failed,
                explanation=CanaryExclusionRule().explain(canary_total),
                counterfactual_sli=_ratio(max(cf_t - cf_f, 0), cf_t),
                counterfactual_error_rate=_error_rate(cf_f, cf_t),
            )
        )
    if cfg.exclude_mesh_rejected:
        cf_t, cf_f = _apply(cfg.exclude_canary, False, cfg.exclude_retries)
        reports.append(
            ExclusionReport(
                rule="mesh_rejected",
                enabled=True,
                removed_count=mesh_rejected_total,
                removed_error_count=mesh_rejected_total,
                explanation=MeshRejectedExclusionRule().explain(mesh_rejected_total),
                counterfactual_sli=_ratio(max(cf_t - cf_f, 0), cf_t),
                counterfactual_error_rate=_error_rate(cf_f, cf_t),
            )
        )
    if cfg.exclude_retries:
        cf_t, cf_f = _apply(cfg.exclude_canary, cfg.exclude_mesh_rejected, False)
        reports.append(
            ExclusionReport(
                rule="retries",
                enabled=True,
                removed_count=retry_attempts,
                removed_error_count=retry_failed,
                explanation=RetryExclusionRule().explain(retry_attempts),
                counterfactual_sli=_ratio(max(cf_t - cf_f, 0), cf_t),
                counterfactual_error_rate=_error_rate(cf_f, cf_t),
            )
        )

    int_t, int_f = _apply(cfg.exclude_canary, cfg.exclude_mesh_rejected, False)
    internal_err_rate = _error_rate(int_f, int_t)
    retry_amp: float | None = None
    if err_rate and err_rate > 0 and internal_err_rate is not None:
        retry_amp = internal_err_rate / err_rate

    load_amp: float | None = None
    if upstream_rq_total is not None and upstream_rq_retry is not None:
        denom = upstream_rq_total - upstream_rq_retry
        if denom > 0:
            load_amp = upstream_rq_total / denom

    return SliEvaluation(
        source="metric_series",
        total_requests=total,
        successful_requests=good,
        failed_requests=failed,
        sli=sli,
        error_rate=err_rate,
        raw_total=raw_total,
        raw_failed=raw_failed,
        raw_sli=_ratio(max(raw_total - raw_failed, 0), raw_total),
        raw_error_rate=_error_rate(raw_failed, raw_total),
        exclusions=tuple(reports),
        low_traffic_guard_triggered=total < low_traffic_min_requests,
        low_traffic_min_requests=low_traffic_min_requests,
        canary_total=canary_total,
        canary_failed=canary_failed,
        canary_error_rate=_error_rate(canary_failed, canary_total),
        mesh_rejected_total=mesh_rejected_total,
        shed_rate=_error_rate(mesh_rejected_total, raw_total),
        retry_attempts=retry_attempts,
        internal_error_rate=internal_err_rate,
        retry_amplification=retry_amp,
        load_amplification=load_amp,
    )


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile over a non-empty sorted list."""
    n = len(sorted_values)
    idx = max(0, min(n - 1, int((pct / 100.0) * n + 0.999999999) - 1))
    return sorted_values[idx]


def evaluate_latency_sli(
    observations: list[RequestObservation],
    policy: ExclusionPolicy | None = None,
    *,
    threshold_ms: float = 500.0,
    low_traffic_min_requests: int = 100,
) -> LatencySliEvaluation:
    """Compute latency SLI and per-route p99 breakdown (R8, Scenario N gray failure)."""
    active_rules = build_exclusion_rules(policy or ExclusionPolicy())
    filtered = [
        obs for obs in observations if not any(rule.matches(obs) for rule in active_rules)
    ]

    total = len(filtered)
    if total == 0:
        return LatencySliEvaluation(
            threshold_ms=threshold_ms,
            total_requests=0,
            good_requests=0,
            sli=None,
            p50_ms=None,
            p95_ms=None,
            p99_ms=None,
            breached=False,
            low_traffic_guard_triggered=True,
            routes=(),
        )

    latencies = sorted(obs.latency_ms for obs in filtered)
    good = sum(1 for ms in latencies if ms <= threshold_ms)
    p50 = _percentile(latencies, 50.0)
    p95 = _percentile(latencies, 95.0)
    p99 = _percentile(latencies, 99.0)

    by_route: dict[str, list[float]] = {}
    for obs in filtered:
        by_route.setdefault(obs.route, []).append(obs.latency_ms)

    route_summaries: list[RouteLatencySummary] = []
    for route in sorted(by_route):
        vals = sorted(by_route[route])
        r_p99 = _percentile(vals, 99.0)
        r_good = sum(1 for ms in vals if ms <= threshold_ms)
        route_summaries.append(
            RouteLatencySummary(
                route=route,
                total_requests=len(vals),
                p50_ms=_percentile(vals, 50.0),
                p95_ms=_percentile(vals, 95.0),
                p99_ms=r_p99,
                within_threshold_ratio=r_good / len(vals),
                breached=r_p99 > threshold_ms,
            )
        )

    return LatencySliEvaluation(
        threshold_ms=threshold_ms,
        total_requests=total,
        good_requests=good,
        sli=good / total,
        p50_ms=p50,
        p95_ms=p95,
        p99_ms=p99,
        breached=p99 > threshold_ms or any(r.breached for r in route_summaries),
        low_traffic_guard_triggered=total < low_traffic_min_requests,
        routes=tuple(route_summaries),
    )


def evaluate_per_merchant_sli(
    observations: list[RequestObservation],
    policy: ExclusionPolicy | None = None,
    *,
    low_traffic_min_requests: int = 10,
) -> dict[str, SliEvaluation]:
    """Compute per-merchant SLI to catch single-merchant failures inside healthy aggregates (R8)."""
    by_merchant: dict[str, list[RequestObservation]] = {}
    for obs in observations:
        if obs.merchant_id:
            by_merchant.setdefault(obs.merchant_id, []).append(obs)

    return {
        merchant_id: evaluate_sli_from_requests(
            rows, policy, low_traffic_min_requests=low_traffic_min_requests
        )
        for merchant_id, rows in sorted(by_merchant.items())
    }
