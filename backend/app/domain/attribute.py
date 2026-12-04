"""Pure-domain attribution, abstention, blast radius & severity engine (R3, R10).

Ranks multi-source change candidates (git, gitops, k8s_audit, feature_flag) by
failure-mechanism match, exact target alignment (preventing near-identical name decoys),
and temporal causality. Abstains to NEEDS_REVIEW when evidence is missing, weak, or
ambiguous. Computes per-service/route/pod/merchant blast radius and calibrated severity.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime, timedelta
from typing import Literal

from app.domain.burn_rate import BurnRateEvaluation
from app.domain.correlate import CorrelationResult, FailureMode
from app.domain.models import (
    ConfigRevision,
    IncidentStatus,
    LogLine,
    RequestObservation,
    Severity,
    TraceSpan,
)
from app.domain.observe import (
    ExclusionPolicy,
    LatencySliEvaluation,
    SliEvaluation,
    build_exclusion_rules,
)

# Maps each classified failure mode to (field_keywords, object_kinds) that can causally produce it.
_MECHANISM_RULES: dict[FailureMode, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "upstream_overflow": (
        (
            "maxconnections",
            "http1maxpendingrequests",
            "http2maxrequests",
            "maxrequestsperconnection",
            "connectionpool",
            "circuitbreaker",
        ),
        ("DestinationRule",),
    ),
    "no_healthy_upstream": (
        (
            "outlierdetection",
            "consecutive5xxerrors",
            "consecutivegatewayerrors",
            "baseejectiontime",
            "maxejectionpercent",
            "selector",
            "endpoints",
            "replicas",
            "subset",
        ),
        ("DestinationRule", "Service", "Deployment", "VirtualService"),
    ),
    "upstream_request_timeout": (
        ("timeout", "pertrytimeout", "idletimeout", "connecttimeout"),
        ("VirtualService", "DestinationRule", "EnvoyFilter"),
    ),
    "upstream_connection_termination": (
        ("idletimeout", "maxrequestsperconnection", "tls", "mtls", "keepalive", "connectionpool"),
        ("DestinationRule", "PeerAuthentication", "VirtualService"),
    ),
    "mesh_rate_limited": (
        ("ratelimit", "tokenbucket", "local_rate_limit", "max_tokens", "tokens_per_fill"),
        ("EnvoyFilter", "DestinationRule"),
    ),
    "retry_limit_exceeded": (
        ("retries", "attempts", "pertrytimeout", "retryon", "retrypolicy"),
        ("VirtualService",),
    ),
    "latency_degradation": (
        ("timeout", "pool", "cache", "flag", "feature", "batch", "concurrency", "threads"),
        ("FeatureFlag", "ConfigMap", "Deployment", "DestinationRule", "VirtualService"),
    ),
    "genuine_upstream_503": (
        ("image", "version", "flag", "feature", "env", "db", "pool", "replicas"),
        ("Deployment", "Rollout", "FeatureFlag", "ConfigMap"),
    ),
    "unknown": ((), ()),
}

_COSMETIC_FIELD_TOKENS: tuple[str, ...] = (
    "annotation",
    "label",
    "comment",
    "description",
    "readme",
    "docs",
    "owner",
)

CAUSAL_SCORE_THRESHOLD = 0.55
AMBIGUITY_MARGIN = 0.12
MAX_LOOKBACK = timedelta(hours=24)


@dataclass(frozen=True)
class EvidenceItem:
    evidence_type: Literal["metric", "log", "trace", "change_event", "gap"]
    evidence_ref_id: str
    summary: str
    query_expr: str | None = None


@dataclass(frozen=True)
class AttributionCandidate:
    change_event_id: str | None
    mesh_object_id: str | None
    field: str | None
    previous_value: str | None
    current_value: str | None
    source_type: str | None
    failure_mode: FailureMode
    rank: int
    score: float
    status: Literal["proposed", "confirmed", "ruled_out", "declined", "corrected"]
    rationale: str
    evidence: tuple[EvidenceItem, ...] = dataclass_field(default_factory=tuple)


@dataclass(frozen=True)
class BlastRadiusEntry:
    service_id: str
    route: str | None
    pod_name: str | None
    merchant_id: str | None
    user_visible_requests: int
    user_visible_error_rate: float


@dataclass(frozen=True)
class AttributionOutcome:
    service_id: str
    recommended_status: IncidentStatus
    abstained: bool
    abstention_reason: str | None
    severity: Severity
    severity_reason: str
    failure_mode: FailureMode
    candidates: tuple[AttributionCandidate, ...]
    blast_radius: tuple[BlastRadiusEntry, ...]
    evidence_gaps: tuple[EvidenceItem, ...]


def _mesh_object_id(rev: ConfigRevision) -> str:
    return f"{rev.object_kind}/{rev.object_name}"


def _effective_change_time(rev: ConfigRevision) -> datetime:
    return rev.synced_at or rev.merged_at or rev.committed_at


def _target_matches(
    rev: ConfigRevision,
    involved_services: set[str],
    target_services: set[str],
    mesh_object_service_map: dict[str, str],
) -> tuple[bool, bool, str]:
    """Return (matches_target, is_exact_target_service, note) without loose substring false positives."""
    fq_id = _mesh_object_id(rev)
    mapped_service = mesh_object_service_map.get(fq_id)

    # Check exact target service first (e.g. ledger-service for payments-api -> ledger-service UO).
    if rev.object_name in target_services or (mapped_service and mapped_service in target_services):
        return True, True, f"exact match on failing target service ({mapped_service or rev.object_name})"

    # Check exact involved service (e.g. payments-api or VirtualService/payments-to-ledger).
    if rev.object_name in involved_services or (mapped_service and mapped_service in involved_services):
        return True, False, f"exact match on involved service ({mapped_service or rev.object_name})"

    # VirtualService naming convention "<caller>-to-<callee>" where both ends are exact service IDs.
    if rev.object_kind == "VirtualService" and "-to-" in rev.object_name:
        caller, callee = rev.object_name.split("-to-", 1)
        if callee in target_services or caller in involved_services:
            return True, callee in target_services, f"VirtualService route {caller}->{callee} on failing path"

    # FeatureFlag naming convention "<service>.<flag>" or "<service>/<flag>" with exact prefix.
    if rev.object_kind == "FeatureFlag":
        prefix = rev.object_name.split(".", 1)[0].split("/", 1)[0]
        if prefix in target_services or prefix in involved_services:
            return True, prefix in target_services, f"FeatureFlag scoped to {prefix}"

    return False, False, f"off-path/unrelated target '{fq_id}' (not in {sorted(involved_services)})"


def _score_candidate(
    rev: ConfigRevision,
    *,
    correlation: CorrelationResult,
    window_start: datetime,
    window_end: datetime,
    mesh_object_service_map: dict[str, str],
) -> tuple[float, Literal["proposed", "ruled_out"], str]:
    """Score a change revision against the classified failure mode, target, and time window."""
    mode = correlation.classification.failure_mode
    field_lower = rev.field.lower()
    reasons: list[str] = []

    # 1. Temporal check: reject post-incident or stale (> 24h) changes.
    eff_time = _effective_change_time(rev)
    if eff_time > window_end:
        return (
            0.0,
            "ruled_out",
            (
                f"Ruled out: {rev.source_type} change {rev.id} took effect at {eff_time.isoformat()} "
                f"after incident window end ({window_end.isoformat()})."
            ),
        )
    if eff_time < window_start - MAX_LOOKBACK:
        return (
            0.0,
            "ruled_out",
            f"Ruled out: {rev.source_type} change {rev.id} is older than 24h before incident window.",
        )

    # 2. Reject purely cosmetic/non-functional fields.
    if any(tok in field_lower for tok in _COSMETIC_FIELD_TOKENS):
        return (
            0.05,
            "ruled_out",
            f"Ruled out: change to cosmetic field '{rev.field}' cannot cause {mode}.",
        )

    # 3. Exact target alignment (blocks near-identical name decoys like fx-rates-cache vs fx-rates-service).
    involved = set(correlation.involved_services)
    targets = set(correlation.target_services)
    matches_target, is_exact_target, target_note = _target_matches(
        rev, involved, targets, mesh_object_service_map
    )
    if not matches_target:
        return (
            0.05,
            "ruled_out",
            f"Ruled out: {target_note}.",
        )

    score = 0.30 if is_exact_target else 0.22
    reasons.append(target_note)

    # 4. Failure-mechanism match.
    field_keywords, allowed_kinds = _MECHANISM_RULES.get(mode, ((), ()))
    field_hit = any(kw in field_lower for kw in field_keywords)
    kind_hit = rev.object_kind in allowed_kinds

    if field_hit and kind_hit:
        score += 0.45
        reasons.append(f"field '{rev.field}' on {rev.object_kind} directly matches {mode} mechanism")
    elif field_hit:
        score += 0.35
        reasons.append(f"field '{rev.field}' matches {mode} mechanism")
    elif kind_hit:
        score += 0.12
        reasons.append(f"object_kind {rev.object_kind} is plausible for {mode} but field '{rev.field}' is indirect")
    else:
        return (
            round(min(score, 0.25), 3),
            "ruled_out",
            f"Ruled out: {rev.object_kind}.{rev.field} does not match {mode} failure mechanism ({target_note}).",
        )

    # 5. Temporal proximity bonus (changes within 30 min of incident start score higher).
    delta = abs((eff_time - window_start).total_seconds())
    if delta <= 1800:
        score += 0.18
        reasons.append(f"occurred within {int(delta)}s of incident window ({rev.source_type})")
    elif delta <= 7200:
        score += 0.10
        reasons.append(f"occurred within 2h of incident window ({rev.source_type})")
    else:
        score += 0.04

    # 6. Orphan CLIENT span corroboration for mesh-originated modes.
    if correlation.classification.has_orphan_client_spans and correlation.classification.is_mesh_originated:
        score += 0.07
        reasons.append("corroborated by orphan CLIENT span(s)")

    clamped = round(min(score, 1.0), 3)
    status: Literal["proposed", "ruled_out"] = (
        "proposed" if clamped >= CAUSAL_SCORE_THRESHOLD else "ruled_out"
    )
    prefix = "Causal candidate" if status == "proposed" else "Weak match"
    return clamped, status, f"{prefix} ({rev.source_type}): " + "; ".join(reasons) + "."


def _build_supporting_evidence(
    rev: ConfigRevision | None,
    correlation: CorrelationResult,
) -> tuple[EvidenceItem, ...]:
    items: list[EvidenceItem] = []
    if rev is not None:
        items.append(
            EvidenceItem(
                evidence_type="change_event",
                evidence_ref_id=rev.id,
                summary=(
                    f"[{rev.source_type}] {_mesh_object_id(rev)} {rev.field}: "
                    f"{rev.previous_value} -> {rev.current_value} by {rev.author}"
                ),
            )
        )
    for mid in correlation.supporting_metric_ids[:5]:
        items.append(
            EvidenceItem(
                evidence_type="metric",
                evidence_ref_id=mid,
                summary=f"Supporting error/mesh metric {mid}",
            )
        )
    for lid in correlation.supporting_log_ids[:5]:
        items.append(
            EvidenceItem(
                evidence_type="log",
                evidence_ref_id=lid,
                summary=f"Correlated log line {lid}",
            )
        )
    for tid in correlation.supporting_trace_ids[:5]:
        items.append(
            EvidenceItem(
                evidence_type="trace",
                evidence_ref_id=tid,
                summary=f"Correlated trace {tid}",
            )
        )
    for gap in correlation.evidence_gaps:
        items.append(
            EvidenceItem(
                evidence_type="gap",
                evidence_ref_id=gap.gap_id,
                summary=gap.summary,
            )
        )
    return tuple(items)


def compute_blast_radius(
    *,
    service_id: str,
    requests: list[RequestObservation],
    policy: ExclusionPolicy,
    logs: list[LogLine],
    traces: list[TraceSpan],
) -> tuple[BlastRadiusEntry, ...]:
    """Compute per-(service, route, pod, merchant) user-visible blast radius."""
    rules = build_exclusion_rules(policy)
    kept = [r for r in requests if not any(rule.matches(r) for rule in rules)]

    # Extract any pod names observed in error logs or spans.
    pods_by_service: dict[str, set[str]] = defaultdict(set)
    for line in logs:
        pod = line.attributes.get("pod_name") or line.attributes.get("k8s.pod.name")
        if pod:
            pods_by_service[line.service].add(str(pod))
    for sp in traces:
        pod = sp.attributes.get("pod_name") or sp.attributes.get("k8s.pod.name")
        if pod:
            pods_by_service[sp.service].add(str(pod))

    if not kept:
        return ()

    buckets: dict[tuple[str, str, str | None], list[int]] = {}
    for r in kept:
        key = (r.service, r.route, r.merchant_id)
        if key not in buckets:
            buckets[key] = [0, 0]
        buckets[key][0] += 1
        if r.outcome != "success":
            buckets[key][1] += 1

    entries: list[BlastRadiusEntry] = []
    for (svc, route, merchant_id), (total, failed) in sorted(
        buckets.items(),
        key=lambda kv: (-(kv[1][1] / kv[1][0] if kv[1][0] else 0.0), -kv[1][0], kv[0]),
    ):
        err_rate = failed / total if total else 0.0
        pod_list = sorted(pods_by_service.get(svc, set()))
        pod_name = pod_list[0] if len(pod_list) == 1 else (",".join(pod_list) if pod_list else None)
        entries.append(
            BlastRadiusEntry(
                service_id=svc,
                route=route,
                pod_name=pod_name,
                merchant_id=merchant_id,
                user_visible_requests=total,
                user_visible_error_rate=round(err_rate, 6),
            )
        )
    return tuple(entries)


def compute_severity(
    *,
    is_edge_path: bool,
    sli: SliEvaluation,
    latency_sli: LatencySliEvaluation,
    burn_rate: BurnRateEvaluation,
    blast_radius: tuple[BlastRadiusEntry, ...],
    abstained: bool,
    failure_mode: FailureMode,
    degraded_pod_name: str | None = None,
) -> tuple[Severity, str]:
    """Assign calibrated incident severity with a human-readable severity_reason."""
    if sli.low_traffic_guard_triggered and not latency_sli.breached and degraded_pod_name is None:
        return (
            Severity.UNATTRIBUTED,
            f"Low-traffic guard triggered ({sli.total_requests} < {sli.low_traffic_min_requests} requests); severity unattributed.",
        )

    err_rate = sli.error_rate if sli.error_rate is not None else 0.0
    tier = burn_rate.highest_firing_tier
    affected_merchants = {b.merchant_id for b in blast_radius if b.merchant_id and b.user_visible_error_rate > 0.01}
    all_merchants = {b.merchant_id for b in blast_radius if b.merchant_id}
    single_merchant_only = len(all_merchants) > 1 and len(affected_merchants) == 1

    if is_edge_path and not single_merchant_only and (tier == 1 or err_rate >= 0.05):
        return (
            Severity.SEV_1,
            f"Edge-path service burning at tier={tier} with user-visible error rate {err_rate:.2%} (>= 5% / tier-1).",
        )

    if is_edge_path and (
        tier == 2
        or err_rate >= 0.01
        or latency_sli.breached
        or single_merchant_only
        or degraded_pod_name is not None
    ):
        if degraded_pod_name is not None and err_rate < 0.01:
            return (
                Severity.SEV_2,
                f"Single pod degraded ({degraded_pod_name}) among healthy replicas; no SLO budget burn.",
            )
        if single_merchant_only:
            merchant = next(iter(affected_merchants))
            return (
                Severity.SEV_2,
                f"Localized single-merchant outage ({merchant}) on edge-path service; broad traffic unaffected.",
            )
        if latency_sli.breached and err_rate < 0.01:
            return (
                Severity.SEV_2,
                f"Edge-path latency p99 SLO breached (p99={latency_sli.p99_ms:.1f}ms > {latency_sli.threshold_ms:.0f}ms).",
            )
        return (
            Severity.SEV_2,
            f"Edge-path service degraded (tier={tier}, user-visible error rate {err_rate:.2%}).",
        )

    if tier in (3, 4) or err_rate > 0.001 or (not is_edge_path and (err_rate > 0 or latency_sli.breached)):
        return (
            Severity.SEV_3,
            f"Moderate/off-edge degradation (is_edge={is_edge_path}, tier={tier}, error rate {err_rate:.2%}).",
        )

    if abstained and failure_mode == "unknown":
        return (
            Severity.UNATTRIBUTED,
            "Insufficient telemetry and no active SLO breach; severity remains UNATTRIBUTED.",
        )

    return (
        Severity.UNATTRIBUTED,
        "No user-visible SLO or latency breach observed after exclusions.",
    )


def attribute_incident(
    *,
    service_id: str,
    is_edge_path: bool,
    window_start: datetime,
    window_end: datetime,
    correlation: CorrelationResult,
    changes: list[ConfigRevision],
    requests: list[RequestObservation],
    policy: ExclusionPolicy,
    sli: SliEvaluation,
    latency_sli: LatencySliEvaluation,
    burn_rate: BurnRateEvaluation,
    logs: list[LogLine],
    traces: list[TraceSpan],
    mesh_object_service_map: dict[str, str] | None = None,
) -> AttributionOutcome:
    """Rank change candidates, decide attribution vs abstention, and compute blast radius & severity."""
    obj_map = mesh_object_service_map or {}
    mode = correlation.classification.failure_mode

    blast_radius = compute_blast_radius(
        service_id=service_id,
        requests=requests,
        policy=policy,
        logs=logs,
        traces=traces,
    )

    gap_items = tuple(
        EvidenceItem(
            evidence_type="gap",
            evidence_ref_id=g.gap_id,
            summary=g.summary,
        )
        for g in correlation.evidence_gaps
    )

    scored: list[tuple[float, Literal["proposed", "ruled_out"], str, ConfigRevision]] = []
    for rev in changes:
        score, status, rationale = _score_candidate(
            rev,
            correlation=correlation,
            window_start=window_start,
            window_end=window_end,
            mesh_object_service_map=obj_map,
        )
        scored.append((score, status, rationale, rev))

    scored.sort(key=lambda item: (-item[0], item[3].id))

    candidates: list[AttributionCandidate] = []
    for idx, (score, status, rationale, rev) in enumerate(scored, start=1):
        candidates.append(
            AttributionCandidate(
                change_event_id=rev.id,
                mesh_object_id=_mesh_object_id(rev),
                field=rev.field,
                previous_value=rev.previous_value,
                current_value=rev.current_value,
                source_type=rev.source_type,
                failure_mode=mode,
                rank=idx,
                score=score,
                status=status,
                rationale=rationale,
                evidence=_build_supporting_evidence(rev, correlation),
            )
        )

    proposed = [c for c in candidates if c.status == "proposed"]
    critical_gaps = [g for g in correlation.evidence_gaps if g.severity == "critical"]

    abstained = False
    abstention_reason: str | None = None

    if mode == "unknown" or critical_gaps:
        abstained = True
        abstention_reason = (
            "Critical telemetry gap(s) prevent reliable causal attribution: "
            + "; ".join(g.summary for g in critical_gaps)
            if critical_gaps
            else "Failure mode could not be classified from available telemetry."
        )
    elif not proposed:
        abstained = True
        if not changes:
            abstention_reason = (
                f"Classified failure_mode={mode}, but no change events were recorded in the window; "
                "abstaining for operator review."
            )
        else:
            abstention_reason = (
                f"Classified failure_mode={mode}, but all {len(changes)} change event(s) were ruled out "
                "by mechanism/target/time checks; abstaining for operator review."
            )
    elif len(proposed) >= 2 and (proposed[0].score - proposed[1].score) < AMBIGUITY_MARGIN:
        abstained = True
        abstention_reason = (
            f"Ambiguous attribution: top candidates {proposed[0].change_event_id} "
            f"({proposed[0].score:.2f}) and {proposed[1].change_event_id} ({proposed[1].score:.2f}) "
            "are within ambiguity margin; abstaining for operator review."
        )

    if abstained and not candidates:
        # Record a synthetic unattributed/declined entry carrying telemetry + gap evidence.
        candidates.append(
            AttributionCandidate(
                change_event_id=None,
                mesh_object_id=None,
                field=None,
                previous_value=None,
                current_value=None,
                source_type=None,
                failure_mode=mode,
                rank=1,
                score=0.0,
                status="declined",
                rationale=abstention_reason or "Abstained due to insufficient evidence.",
                evidence=_build_supporting_evidence(None, correlation),
            )
        )

    degraded_pod: str | None = None
    for line in logs:
        if "crashloopbackoff" in line.message.lower() or "oomkilled" in line.message.lower():
            pod = line.attributes.get("pod_name") or line.attributes.get("k8s.pod.name")
            if pod:
                degraded_pod = str(pod)
                break

    recommended_status = IncidentStatus.NEEDS_REVIEW if abstained else IncidentStatus.ATTRIBUTED
    severity, severity_reason = compute_severity(
        is_edge_path=is_edge_path,
        sli=sli,
        latency_sli=latency_sli,
        burn_rate=burn_rate,
        blast_radius=blast_radius,
        abstained=abstained,
        failure_mode=mode,
        degraded_pod_name=degraded_pod,
    )

    return AttributionOutcome(
        service_id=service_id,
        recommended_status=recommended_status,
        abstained=abstained,
        abstention_reason=abstention_reason,
        severity=severity,
        severity_reason=severity_reason,
        failure_mode=mode,
        candidates=tuple(candidates),
        blast_radius=blast_radius,
        evidence_gaps=gap_items,
    )
