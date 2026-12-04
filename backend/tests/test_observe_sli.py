"""Unit tests for pure-domain SLI & configurable Strategy/Specification exclusions (Step 2.2)."""

from datetime import UTC, datetime

import pytest

from app.domain.models import MetricSeries, RequestObservation
from app.domain.observe import (
    ExclusionPolicy,
    evaluate_latency_sli,
    evaluate_per_merchant_sli,
    evaluate_sli_from_metrics,
    evaluate_sli_from_requests,
)

T0 = datetime(2026, 12, 2, 20, 0, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 2, 20, 5, 0, tzinfo=UTC)


def _make_reqs(
    count: int,
    *,
    outcome: str = "success",
    attempt_number: int = 1,
    is_canary: bool = False,
    mesh_rejected: bool = False,
    latency_ms: float = 45.0,
    route: str = "/v1/payments/charge",
    merchant_id: str | None = None,
    start_idx: int = 1,
) -> list[RequestObservation]:
    return [
        RequestObservation(
            id=f"REQ-{start_idx + i:05d}",
            timestamp=T0,
            route=route,
            service="payments-api",
            outcome=outcome,
            attempt_number=attempt_number,
            is_canary=is_canary,
            mesh_rejected=mesh_rejected,
            latency_ms=latency_ms,
            merchant_id=merchant_id,
        )
        for i in range(count)
    ]


def test_scenario_a_connection_pool_collapse_both_paths() -> None:
    reqs = _make_reqs(25_740, outcome="success") + _make_reqs(4_260, outcome="error", start_idx=25_741)
    req_eval = evaluate_sli_from_requests(reqs)

    metrics = [
        MetricSeries("M1", "http_requests_total", {"service": "payments-api"}, T0, T1, 30_000),
        MetricSeries("M2", "http_requests_errors_total", {"service": "payments-api"}, T0, T1, 4_260),
    ]
    met_eval = evaluate_sli_from_metrics(metrics)

    assert req_eval.error_rate == pytest.approx(0.142, abs=1e-6)
    assert met_eval.error_rate == pytest.approx(0.142, abs=1e-6)
    assert req_eval.sli == pytest.approx(0.858, abs=1e-6)
    assert met_eval.sli == pytest.approx(0.858, abs=1e-6)
    assert not req_eval.low_traffic_guard_triggered


def test_scenario_b_canary_excluded_with_counterfactual_both_paths() -> None:
    # Part II Errata #1 numbers: 4,242 failing canary + 18 of 25,758 stable (0.07%) = 4,260 / 30,000 (14.2%)
    reqs = (
        _make_reqs(4_242, outcome="error", is_canary=True)
        + _make_reqs(18, outcome="error", is_canary=False, start_idx=4_243)
        + _make_reqs(25_740, outcome="success", is_canary=False, start_idx=4_261)
    )
    req_eval = evaluate_sli_from_requests(reqs)

    metrics = [
        MetricSeries("M1", "http_requests_total", {"service": "payments-api"}, T0, T1, 30_000),
        MetricSeries("M2", "http_requests_errors_total", {"service": "payments-api"}, T0, T1, 4_260),
        MetricSeries("M3", "http_requests_total", {"service": "payments-api", "rollout": "canary"}, T0, T1, 4_242),
        MetricSeries("M4", "http_requests_errors_total", {"service": "payments-api", "rollout": "canary"}, T0, T1, 4_242),
        MetricSeries("M5", "http_requests_total", {"service": "payments-api", "rollout": "stable"}, T0, T1, 25_758),
        MetricSeries("M6", "http_requests_errors_total", {"service": "payments-api", "rollout": "stable"}, T0, T1, 18),
    ]
    met_eval = evaluate_sli_from_metrics(metrics)

    for res in (req_eval, met_eval):
        assert res.total_requests == 25_758
        assert res.failed_requests == 18
        assert res.error_rate == pytest.approx(18 / 25_758, abs=1e-6)
        assert res.raw_error_rate == pytest.approx(0.142, abs=1e-6)
        assert res.canary_error_rate == pytest.approx(1.0)
        canary_rep = next(e for e in res.exclusions if e.rule == "canary")
        assert canary_rep.removed_count == 4_242
        assert canary_rep.explanation == "removed 4,242 requests: rollout = canary"
        assert canary_rep.counterfactual_error_rate == pytest.approx(0.142, abs=1e-6)


def test_scenario_c_mesh_shedding_excluded_and_shed_rate_reported_both_paths() -> None:
    reqs = _make_reqs(9_000, outcome="error", mesh_rejected=True) + _make_reqs(
        21_000, outcome="success", start_idx=9_001
    )
    req_eval = evaluate_sli_from_requests(reqs)

    metrics = [
        MetricSeries("M1", "http_requests_total", {"service": "payments-api"}, T0, T1, 30_000),
        MetricSeries("M2", "http_requests_errors_total", {"service": "payments-api"}, T0, T1, 9_000),
        MetricSeries("M3", "http_requests_errors_total", {"service": "payments-api", "status": "429"}, T0, T1, 9_000),
        MetricSeries("M4", "envoy_http_local_rate_limited", {"service": "payments-api"}, T0, T1, 9_000),
    ]
    met_eval = evaluate_sli_from_metrics(metrics)

    for res in (req_eval, met_eval):
        assert res.total_requests == 21_000
        assert res.failed_requests == 0
        assert res.sli == pytest.approx(1.0)
        assert res.shed_rate == pytest.approx(0.30, abs=1e-6)
        mesh_rep = next(e for e in res.exclusions if e.rule == "mesh_rejected")
        assert mesh_rep.removed_count == 9_000
        assert mesh_rep.counterfactual_error_rate == pytest.approx(0.30, abs=1e-6)


def test_scenario_d_retries_amplification_and_exclusion_both_paths() -> None:
    # 30,000 original (1,200 failed = 4%) + 2,400 retry attempts (all failed) = 32,400 total, 3,600 failed (11.11%)
    reqs = (
        _make_reqs(28_800, outcome="success", attempt_number=1)
        + _make_reqs(1_200, outcome="error", attempt_number=1, start_idx=28_801)
        + _make_reqs(1_200, outcome="error", attempt_number=2, start_idx=30_001)
        + _make_reqs(1_200, outcome="error", attempt_number=3, start_idx=31_201)
    )
    req_eval = evaluate_sli_from_requests(reqs)

    metrics = [
        MetricSeries("M1", "http_requests_total", {"service": "payments-api"}, T0, T1, 32_400),
        MetricSeries("M2", "http_requests_errors_total", {"service": "payments-api"}, T0, T1, 3_600),
        MetricSeries("M3", "upstream_rq_total", {"service": "payments-api"}, T0, T1, 32_400),
        MetricSeries("M4", "upstream_rq_retry", {"service": "payments-api"}, T0, T1, 2_400),
    ]
    met_eval = evaluate_sli_from_metrics(metrics)

    for res in (req_eval, met_eval):
        assert res.total_requests == 30_000
        assert res.failed_requests == 1_200
        assert res.error_rate == pytest.approx(0.04, abs=1e-6)
        assert res.internal_error_rate == pytest.approx(3_600 / 32_400, abs=1e-6)
        assert res.load_amplification == pytest.approx(32_400 / 30_000, abs=1e-6)
        retry_rep = next(e for e in res.exclusions if e.rule == "retries")
        assert retry_rep.removed_count == 2_400


def test_scenario_n_gray_failure_latency_sli_and_route_isolation() -> None:
    reqs = (
        _make_reqs(500, outcome="success", route="/v1/payments/charge", latency_ms=80.0)
        + _make_reqs(100, outcome="success", route="/v1/payments/refund", latency_ms=920.0, start_idx=501)
        + _make_reqs(100, outcome="success", route="/v1/payments/capture", latency_ms=850.0, start_idx=601)
    )
    avail = evaluate_sli_from_requests(reqs)
    lat = evaluate_latency_sli(reqs, threshold_ms=500.0)

    assert avail.sli == pytest.approx(1.0)
    assert lat.breached is True
    assert lat.p99_ms == pytest.approx(920.0)
    breached_routes = {r.route for r in lat.routes if r.breached}
    assert breached_routes == {"/v1/payments/refund", "/v1/payments/capture"}


def test_per_merchant_sli_catches_single_merchant_outage_and_low_traffic_guard() -> None:
    reqs = (
        _make_reqs(1_980, outcome="success", merchant_id="M-1001")
        + _make_reqs(20, outcome="error", merchant_id="M-1007", start_idx=1_981)
    )
    agg = evaluate_sli_from_requests(reqs)
    per_merchant = evaluate_per_merchant_sli(reqs, low_traffic_min_requests=10)

    assert agg.sli == pytest.approx(0.99)
    assert per_merchant["M-1007"].error_rate == pytest.approx(1.0)
    assert per_merchant["M-1001"].sli == pytest.approx(1.0)

    # Low traffic guard
    tiny = evaluate_sli_from_requests(_make_reqs(5), low_traffic_min_requests=100)
    assert tiny.low_traffic_guard_triggered is True


def test_disabling_exclusions_via_policy_changes_result_without_code_change() -> None:
    reqs = _make_reqs(50, outcome="error", is_canary=True) + _make_reqs(
        950, outcome="success", start_idx=51
    )
    with_ex = evaluate_sli_from_requests(reqs, ExclusionPolicy(exclude_canary=True))
    without_ex = evaluate_sli_from_requests(reqs, ExclusionPolicy(exclude_canary=False))

    assert with_ex.error_rate == pytest.approx(0.0)
    assert without_ex.error_rate == pytest.approx(0.05)
    assert all(e.rule != "canary" for e in without_ex.exclusions)
