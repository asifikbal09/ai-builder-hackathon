"""Unit tests for 4-tier multi-window burn rate engine (Step 2.3 — R1, R8)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.burn_rate import (
    MinuteCounter,
    detect_scrape_gaps,
    evaluate_burn_rate,
    export_openslo,
    export_prometheus_rules,
    normalize_cumulative_counters,
)

T0 = datetime(2026, 12, 2, 20, 0, 0, tzinfo=UTC)


def _uniform_buckets(
    minutes: int,
    *,
    total_per_min: float = 6_000.0,
    failed_per_min: float = 0.0,
    start: datetime = T0,
) -> list[MinuteCounter]:
    return [
        MinuteCounter(
            minute_start=start + timedelta(minutes=i),
            total_requests=total_per_min,
            failed_requests=failed_per_min,
        )
        for i in range(minutes)
    ]


def test_scenario_a_5min_observed_only_vs_clean_prior_errata_5() -> None:
    # 5 min @ 100 rps = 6,000 req/min; 14.2% error = 852 failed/min (4,260 / 30,000)
    buckets = _uniform_buckets(5, total_per_min=6_000, failed_per_min=852)

    obs_only = evaluate_burn_rate(buckets, objective=0.999, window_assumption="observed_only")
    assert obs_only.is_burning is True
    assert obs_only.highest_firing_tier == 1
    assert obs_only.tiers[0].long_burn_rate == pytest.approx(142.0, abs=1e-6)
    assert obs_only.tiers[0].short_burn_rate == pytest.approx(142.0, abs=1e-6)
    assert obs_only.tiers[0].firing is True
    # Appendix C: 5 min at 142x consumes 1.6435% of 30-day budget
    assert obs_only.error_budget_consumed_ratio == pytest.approx(5 / 43_200 * 142.0, abs=1e-6)

    # Errata #5: with clean prior 55 min, 1h burn is 142 * (5/60) = 11.833x (< 14.4x)
    clean_prior = evaluate_burn_rate(buckets, objective=0.999, window_assumption="clean_prior")
    tier1 = clean_prior.tiers[0]
    assert tier1.long_burn_rate == pytest.approx(142.0 * (5 / 60), abs=1e-4)
    assert tier1.short_burn_rate == pytest.approx(142.0, abs=1e-6)
    assert tier1.firing is False
    assert tier1.short_window_only_firing is True


def test_changing_slo_objective_recomputes_burn_rate_and_tiers() -> None:
    buckets = _uniform_buckets(60, total_per_min=6_000, failed_per_min=852)

    at_999 = evaluate_burn_rate(buckets, objective=0.999)
    at_990 = evaluate_burn_rate(buckets, objective=0.99)

    # 0.142 / 0.001 = 142x -> Tier 1 fires
    assert at_999.highest_firing_tier == 1
    assert at_999.tiers[0].long_burn_rate == pytest.approx(142.0, abs=1e-6)

    # 0.142 / 0.01 = 14.2x -> below Tier 1 (14.4x), but above Tier 2 (6.0x)
    assert at_990.tiers[0].long_burn_rate == pytest.approx(14.2, abs=1e-6)
    assert at_990.tiers[0].firing is False
    assert at_990.highest_firing_tier == 2


def test_72h_slow_burn_fires_only_tier_4() -> None:
    # 72 hours (4,320 min) at 0.15% error rate -> 1.5x burn against 99.9% objective
    buckets = _uniform_buckets(4_320, total_per_min=1_000, failed_per_min=1.5)
    res = evaluate_burn_rate(buckets, objective=0.999)

    assert res.observed_minutes == 4_320
    assert res.no_data_alert is False
    assert res.highest_firing_tier == 4
    assert [t.firing for t in res.tiers] == [False, False, False, True]


def test_cumulative_counter_reset_handled_without_negative_deltas() -> None:
    raw = [
        MinuteCounter(T0 + timedelta(minutes=0), total_requests=100, failed_requests=1),
        MinuteCounter(T0 + timedelta(minutes=1), total_requests=250, failed_requests=3),
        # Pod restarted -> counter resets below previous value
        MinuteCounter(T0 + timedelta(minutes=2), total_requests=80, failed_requests=2),
        MinuteCounter(T0 + timedelta(minutes=3), total_requests=200, failed_requests=4),
    ]
    deltas = normalize_cumulative_counters(raw)
    assert [d.total_requests for d in deltas] == [100, 150, 80, 120]
    assert [d.failed_requests for d in deltas] == [1, 2, 2, 2]


def test_scrape_gap_triggers_no_data_alert() -> None:
    # 20 minutes with a 5-minute scrape outage (minutes 8..12 missing)
    buckets = [
        MinuteCounter(T0 + timedelta(minutes=i), total_requests=1_000, failed_requests=0)
        for i in range(20)
        if not (8 <= i <= 12)
    ]
    res = evaluate_burn_rate(buckets, objective=0.999)
    assert res.no_data_alert is True
    assert len(res.scrape_gaps) == 1
    assert res.scrape_gaps[0].missing_minutes == 5
    assert res.scrape_gaps[0].start == T0 + timedelta(minutes=8)
    assert res.scrape_gaps[0].end == T0 + timedelta(minutes=12)

    # Single-minute blip below min_gap_minutes=2 does not alert
    assert detect_scrape_gaps(buckets, min_gap_minutes=6) == ()


def test_occurrences_vs_timeslices_budgeting() -> None:
    # 60 minutes: 58 clean minutes (1,000 req, 0 fail) + 2 bad minutes (1,000 req, 500 fail each)
    buckets = _uniform_buckets(58, total_per_min=1_000, failed_per_min=0) + _uniform_buckets(
        2, total_per_min=1_000, failed_per_min=500, start=T0 + timedelta(minutes=58)
    )
    occ = evaluate_burn_rate(buckets, objective=0.999, budgeting_method="occurrences")
    ts = evaluate_burn_rate(buckets, objective=0.999, budgeting_method="timeslices")

    # Occurrences: 1,000 / 60,000 = 1.667% (16.67x)
    assert occ.tiers[0].long_error_rate == pytest.approx(1_000 / 60_000, abs=1e-6)
    # Timeslices: 2 / 60 = 3.333% (33.33x)
    assert ts.tiers[0].long_error_rate == pytest.approx(2 / 60, abs=1e-6)
    assert ts.tiers[0].long_burn_rate is not None
    assert occ.tiers[0].long_burn_rate is not None
    assert ts.tiers[0].long_burn_rate > occ.tiers[0].long_burn_rate


def test_openslo_and_prometheus_rule_export() -> None:
    openslo = export_openslo("payments-api", objective=0.999, window_days=30)
    assert openslo["apiVersion"] == "openslo/v1"
    assert openslo["kind"] == "SLO"
    assert openslo["spec"]["service"] == "payments-api"
    assert len(openslo["spec"]["alertPolicies"]) == 4

    prom = export_prometheus_rules("payments-api", objective=0.999)
    rules = prom["groups"][0]["rules"]
    assert len(rules) == 5  # 4 burn tiers + 1 scrape-gap no-data alert
    assert "and" in rules[0]["expr"]
    assert "absent(" in rules[-1]["expr"]
