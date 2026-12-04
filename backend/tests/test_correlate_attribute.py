"""Unit & scenario tests for Step 3: Correlate, Attribute & Blast Radius (R2, R3, R9, R10).

Verifies:
- `response_flags x reporter` failure-mode classification matrix (UO, UH, UT, UC, RL, URX, genuine 503).
- Evidence joins (`trace_id`, `x-request-id`, exemplars), orphan CLIENT spans, and explicit gap reporting.
- Scenarios A, D, E, I, J, K, L, O, P end-to-end against generated compact fixtures.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from app.domain.attribute import attribute_incident
from app.domain.burn_rate import (
    DEFAULT_BURN_TIERS,
    bucket_observations_by_minute,
    evaluate_burn_rate,
)
from app.domain.correlate import classify_failure_mode, correlate_telemetry
from app.domain.models import IncidentStatus, Severity
from app.domain.observe import (
    ExclusionPolicy,
    evaluate_latency_sli,
    evaluate_sli_from_requests,
)
from app.integrations.telemetry.fixture import FixtureTelemetryAdapter

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"

MESH_MAP = {
    "DestinationRule/ledger-service": "ledger-service",
    "DestinationRule/fx-rates-service": "fx-rates-service",
    "DestinationRule/fx-rates-cache": "fx-rates-cache",
    "VirtualService/payments-to-ledger": "payments-api",
    "Deployment/payments-api": "payments-api",
}


async def _run_scenario(scenario_id: str, service_id: str = "payments-api"):
    adapter = FixtureTelemetryAdapter.from_scenario(scenario_id, FIXTURES_DIR)
    assert adapter.window_start is not None and adapter.window_end is not None

    requests = await adapter.query_requests(service_id, adapter.window_start, adapter.window_end)
    metrics = await adapter.query_metrics("*", adapter.window_start, adapter.window_end)
    logs = await adapter.query_logs("*", adapter.window_start, adapter.window_end)
    traces = await adapter.query_traces("*", adapter.window_start, adapter.window_end)
    changes = await adapter.list_changes(
        None,
        adapter.window_start - timedelta(hours=24),
        adapter.window_end + timedelta(hours=1),
    )

    policy = ExclusionPolicy()
    sli = evaluate_sli_from_requests(requests, policy)
    latency_sli = evaluate_latency_sli(requests, policy, threshold_ms=500.0)
    buckets = bucket_observations_by_minute(requests, policy)
    burn_rate = evaluate_burn_rate(buckets, objective=0.999, window_days=30, tiers=DEFAULT_BURN_TIERS)

    corr = correlate_telemetry(
        service_id=service_id,
        metrics=metrics,
        logs=logs,
        traces=traces,
        latency_breached=latency_sli.breached,
    )
    attr = attribute_incident(
        service_id=service_id,
        is_edge_path=True,
        window_start=adapter.window_start,
        window_end=adapter.window_end,
        correlation=corr,
        changes=changes,
        requests=requests,
        policy=policy,
        sli=sli,
        latency_sli=latency_sli,
        burn_rate=burn_rate,
        logs=logs,
        traces=traces,
        mesh_object_service_map=MESH_MAP,
    )
    return sli, corr, attr


@pytest.mark.parametrize(
    ("flags", "reporters", "statuses", "server_5xx", "expected_mode", "expected_mesh"),
    [
        (["UO"], ["source"], [503], False, "upstream_overflow", True),
        (["UH"], ["source"], [503], False, "no_healthy_upstream", True),
        (["UT"], ["source"], [504], False, "upstream_request_timeout", True),
        (["UC"], ["source"], [503], False, "upstream_connection_termination", True),
        (["RL"], ["destination"], [429], False, "mesh_rate_limited", True),
        (["URX"], ["source"], [503], False, "retry_limit_exceeded", True),
        ([], ["destination"], [503], True, "genuine_upstream_503", False),
    ],
)
def test_response_flags_x_reporter_classification_matrix(
    flags: list[str],
    reporters: list[str],
    statuses: list[int],
    server_5xx: bool,
    expected_mode: str,
    expected_mesh: bool,
) -> None:
    res = classify_failure_mode(
        response_flags=flags,
        reporters=reporters,
        status_codes=statuses,
        has_orphan_client_spans=expected_mesh and flags != ["RL"],
        has_server_5xx_spans=server_5xx,
        metric_names=[],
    )
    assert res.failure_mode == expected_mode
    assert res.is_mesh_originated is expected_mesh


async def test_scenario_a_connection_pool_collapse_attributed_sev1() -> None:
    _sli, corr, attr = await _run_scenario("A")
    assert corr.classification.failure_mode == "upstream_overflow"
    assert corr.orphan_client_span_ids == ("SPN-A-001",)
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.abstained is False
    assert attr.severity == Severity.SEV_1
    assert attr.candidates[0].change_event_id == "CFG-014"
    assert attr.candidates[0].mesh_object_id == "DestinationRule/ledger-service"
    assert attr.candidates[0].status == "proposed"


async def test_scenario_d_retries_amplified_attributed_urx() -> None:
    sli, corr, attr = await _run_scenario("D")
    assert sli.retry_amplification == pytest.approx(25 / 9, rel=1e-4)
    assert corr.classification.failure_mode == "retry_limit_exceeded"
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.candidates[0].change_event_id == "CFG-D-001"
    assert attr.candidates[0].mesh_object_id == "VirtualService/payments-to-ledger"


async def test_scenario_e_genuine_upstream_503_abstains_needs_review() -> None:
    _sli, corr, attr = await _run_scenario("E")
    assert corr.classification.failure_mode == "genuine_upstream_503"
    assert corr.classification.is_mesh_originated is False
    assert corr.orphan_client_span_ids == ()
    assert any(g.metric_ids == ("MET-E-002",) for g in corr.correlated_groups)
    assert attr.recommended_status == IncidentStatus.NEEDS_REVIEW
    assert attr.abstained is True
    assert attr.severity == Severity.SEV_1


async def test_scenario_i_near_identical_decoy_ruled_out_and_abstains() -> None:
    _sli, corr, attr = await _run_scenario("I")
    assert corr.classification.failure_mode == "upstream_overflow"
    assert "fx-rates-service" in corr.target_services
    assert attr.recommended_status == IncidentStatus.NEEDS_REVIEW
    assert attr.abstained is True
    assert len(attr.candidates) == 1
    assert attr.candidates[0].change_event_id == "CFG-I-DECOY"
    assert attr.candidates[0].status == "ruled_out"
    assert "off-path" in attr.candidates[0].rationale.lower()


async def test_scenario_j_competing_changes_ranked_by_mechanism() -> None:
    _sli, corr, attr = await _run_scenario("J")
    assert corr.classification.failure_mode == "no_healthy_upstream"
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.abstained is False
    assert attr.candidates[0].change_event_id == "CFG-J-CAUSAL"
    assert attr.candidates[0].status == "proposed"
    ruled_out_ids = {c.change_event_id for c in attr.candidates[1:] if c.status == "ruled_out"}
    assert ruled_out_ids == {"CFG-J-COSMETIC", "CFG-J-UNRELATED"}


async def test_scenario_k_telemetry_gaps_reported_and_abstains() -> None:
    _sli, corr, attr = await _run_scenario("K")
    gap_categories = {g.category for g in corr.evidence_gaps}
    assert "missing_traces" in gap_categories
    assert "broken_trace_join" in gap_categories
    assert "broken_exemplar_join" in gap_categories
    assert attr.recommended_status == IncidentStatus.NEEDS_REVIEW
    assert attr.abstained is True
    assert len(attr.evidence_gaps) >= 3


async def test_scenario_l_multisource_k8s_audit_attributed() -> None:
    _sli, corr, attr = await _run_scenario("L")
    assert corr.classification.failure_mode == "no_healthy_upstream"
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.candidates[0].change_event_id == "CFG-L-K8S"
    assert attr.candidates[0].source_type == "k8s_audit"


async def test_scenario_o_single_merchant_blast_radius_and_feature_flag() -> None:
    _sli, corr, attr = await _run_scenario("O")
    assert corr.classification.failure_mode == "genuine_upstream_503"
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.candidates[0].change_event_id == "CFG-O-FLAG"
    assert attr.candidates[0].source_type == "feature_flag"
    # Single-merchant outage is localized SEV-2 (not broad SEV-1).
    assert attr.severity == Severity.SEV_2
    assert "merchant-alpha" in attr.severity_reason
    by_merchant = {b.merchant_id: b for b in attr.blast_radius}
    assert by_merchant["merchant-alpha"].user_visible_error_rate == pytest.approx(0.8)
    assert by_merchant["merchant-beta"].user_visible_error_rate == 0.0
    assert by_merchant["merchant-alpha"].pod_name == "payments-api-9c2a"


async def test_scenario_p_x_request_id_join_and_timeout_attribution() -> None:
    _sli, corr, attr = await _run_scenario("P")
    assert corr.classification.failure_mode == "upstream_request_timeout"
    assert corr.orphan_client_span_ids == ("SPN-P-001",)
    req_groups = [g for g in corr.correlated_groups if g.join_key_type == "x-request-id"]
    assert len(req_groups) == 1
    assert req_groups[0].join_key == "req-p-7788"
    assert req_groups[0].log_ids == ("LOG-P-001",)
    assert req_groups[0].span_ids == ("SPN-P-001",)
    assert attr.recommended_status == IncidentStatus.ATTRIBUTED
    assert attr.candidates[0].change_event_id == "CFG-P-TIMEOUT"
