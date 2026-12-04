"""Pure-domain Learn stage: Calibration metrics, PIR generator & operator correction reuse (R14).

Zero framework, database, or HTTP imports (enforced by test_architecture.py).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class IncidentSummaryRecord:
    incident_id: str
    service_id: str
    status: str
    severity: str
    top_attribution_status: str | None
    top_failure_mode: str | None


@dataclass(frozen=True)
class CorrectionRecord:
    correction_id: str
    incident_id: str
    service_id: str
    correction_type: str
    original_value: dict[str, Any]
    corrected_value: dict[str, Any]
    rationale: str
    actor: str
    created_at: datetime


@dataclass(frozen=True)
class CalibrationReport:
    total_incidents: int
    resolved_incidents: int
    abstained_incidents: int
    abstention_rate: float | None
    confirmed_attributions: int
    corrected_attributions: int
    declined_attributions: int
    proposed_attributions: int
    attribution_precision: float | None
    total_operator_corrections: int
    guardrail_blocks: dict[str, int]


@dataclass(frozen=True)
class CorrectionHint:
    correction_id: str
    incident_id: str
    service_id: str
    failure_mode: str | None
    corrected_mesh_object_id: str | None
    corrected_field: str | None
    rationale: str
    actor: str
    match_reason: str


@dataclass(frozen=True)
class PirTimelineEntry:
    occurred_at: str
    event_type: str
    actor: str
    note: str


@dataclass(frozen=True)
class PirDocument:
    incident_id: str
    service_id: str
    status: str
    severity: str
    severity_reason: str
    summary: str
    error_budget_consumed: float
    cause_removed_at: str | None
    symptom_resolved_at: str | None
    closed_at: str | None
    closed_by: str | None
    root_cause: dict[str, Any] | None
    evidence_count: int
    blast_radius: tuple[dict[str, Any], ...]
    remediation_actions: tuple[dict[str, Any], ...]
    guardrail_events: tuple[dict[str, Any], ...]
    operator_corrections: tuple[dict[str, Any], ...]
    timeline: tuple[PirTimelineEntry, ...]
    follow_up_actions: tuple[str, ...] = field(default_factory=tuple)


def compute_calibration_metrics(
    *,
    incidents: list[IncidentSummaryRecord],
    guardrail_decisions: list[str],
    total_corrections: int,
) -> CalibrationReport:
    """Compute attribution precision, abstention rate, and guardrail telemetry."""
    total = len(incidents)
    resolved = sum(1 for i in incidents if i.status == "RESOLVED")
    abstained = sum(1 for i in incidents if i.status == "NEEDS_REVIEW")
    abstention_rate = round(abstained / total, 4) if total > 0 else None

    confirmed = sum(1 for i in incidents if i.top_attribution_status == "confirmed")
    corrected = sum(1 for i in incidents if i.top_attribution_status == "corrected")
    declined = sum(1 for i in incidents if i.top_attribution_status == "declined")
    proposed = sum(1 for i in incidents if i.top_attribution_status == "proposed")

    reviewed = confirmed + corrected + declined
    precision = round(confirmed / reviewed, 4) if reviewed > 0 else None

    counts = Counter(d for d in guardrail_decisions if d != "allow")
    guardrail_blocks = {
        "flag_injection": counts.get("flag_injection", 0),
        "reject_output": counts.get("reject_output", 0),
        "budget_breach": counts.get("budget_breach", 0),
        "policy_deny": counts.get("policy_deny", 0),
    }

    return CalibrationReport(
        total_incidents=total,
        resolved_incidents=resolved,
        abstained_incidents=abstained,
        abstention_rate=abstention_rate,
        confirmed_attributions=confirmed,
        corrected_attributions=corrected,
        declined_attributions=declined,
        proposed_attributions=proposed,
        attribution_precision=precision,
        total_operator_corrections=total_corrections,
        guardrail_blocks=guardrail_blocks,
    )


def match_operator_correction_hints(
    corrections: list[CorrectionRecord],
    *,
    service_id: str,
    failure_mode: str | None = None,
    mesh_object_id: str | None = None,
    limit: int = 5,
) -> tuple[CorrectionHint, ...]:
    """Rank prior operator corrections relevant to a recurring service/failure pattern."""
    scored: list[tuple[int, CorrectionHint]] = []
    for corr in corrections:
        if corr.correction_type != "attribution":
            continue
        reasons: list[str] = []
        score = 0
        if corr.service_id == service_id:
            score += 2
            reasons.append(f"same service ({service_id})")

        corr_mode = corr.corrected_value.get("failure_mode") or corr.original_value.get("failure_mode")
        if failure_mode and corr_mode == failure_mode:
            score += 3
            reasons.append(f"same failure_mode ({failure_mode})")

        corr_mesh = corr.corrected_value.get("mesh_object_id") or corr.original_value.get("mesh_object_id")
        if mesh_object_id and corr_mesh == mesh_object_id:
            score += 2
            reasons.append(f"same target ({mesh_object_id})")

        if score == 0:
            continue

        scored.append(
            (
                score,
                CorrectionHint(
                    correction_id=corr.correction_id,
                    incident_id=corr.incident_id,
                    service_id=corr.service_id,
                    failure_mode=str(corr_mode) if corr_mode else None,
                    corrected_mesh_object_id=(
                        str(corr.corrected_value["mesh_object_id"])
                        if corr.corrected_value.get("mesh_object_id")
                        else None
                    ),
                    corrected_field=(
                        str(corr.corrected_value["field"])
                        if corr.corrected_value.get("field")
                        else None
                    ),
                    rationale=corr.rationale,
                    actor=corr.actor,
                    match_reason="; ".join(reasons),
                ),
            )
        )

    scored.sort(key=lambda item: (-item[0], item[1].incident_id))
    return tuple(hint for _, hint in scored[:limit])


def build_pir_document(
    *,
    incident_id: str,
    service_id: str,
    status: str,
    severity: str,
    severity_reason: str,
    summary: str,
    error_budget_consumed: float,
    cause_removed_at: datetime | None,
    symptom_resolved_at: datetime | None,
    closed_at: datetime | None,
    closed_by: str | None,
    root_cause: dict[str, Any] | None,
    evidence_count: int,
    blast_radius: list[dict[str, Any]],
    remediation_actions: list[dict[str, Any]],
    guardrail_events: list[dict[str, Any]],
    operator_corrections: list[dict[str, Any]],
    timeline: list[PirTimelineEntry],
) -> PirDocument:
    """Assemble a structured Post-Incident Review (PIR) with actionable follow-ups."""
    follow_ups: list[str] = []
    if status != "RESOLVED":
        follow_ups.append("Complete recovery verification and human closure before archiving PIR.")
    if operator_corrections:
        follow_ups.append(
            f"Incorporate {len(operator_corrections)} operator correction(s) into attribution scoring rules."
        )
    if guardrail_events:
        follow_ups.append(
            f"Review {len(guardrail_events)} non-allow guardrail event(s) recorded during agent execution."
        )
    if root_cause and root_cause.get("mesh_object_id"):
        follow_ups.append(
            f"Add CI/GitOps policy check on {root_cause['mesh_object_id']} "
            f"({root_cause.get('field') or 'configuration'}) to prevent recurrence."
        )
    if not follow_ups:
        follow_ups.append("Monitor SLO burn rate for 72h to confirm no slow-burn regression.")

    return PirDocument(
        incident_id=incident_id,
        service_id=service_id,
        status=status,
        severity=severity,
        severity_reason=severity_reason,
        summary=summary,
        error_budget_consumed=error_budget_consumed,
        cause_removed_at=cause_removed_at.isoformat() if cause_removed_at else None,
        symptom_resolved_at=symptom_resolved_at.isoformat() if symptom_resolved_at else None,
        closed_at=closed_at.isoformat() if closed_at else None,
        closed_by=closed_by,
        root_cause=root_cause,
        evidence_count=evidence_count,
        blast_radius=tuple(blast_radius),
        remediation_actions=tuple(remediation_actions),
        guardrail_events=tuple(guardrail_events),
        operator_corrections=tuple(operator_corrections),
        timeline=tuple(timeline),
        follow_up_actions=tuple(follow_ups),
    )


def render_pir_markdown(pir: PirDocument) -> str:
    """Render a PirDocument into a clean, blameless Markdown Post-Incident Review."""
    lines = [
        f"# Post-Incident Review — {pir.incident_id}",
        "",
        f"- **Service:** `{pir.service_id}`",
        f"- **Status:** `{pir.status}` | **Severity:** `{pir.severity}` ({pir.severity_reason})",
        f"- **Error Budget Consumed:** `{pir.error_budget_consumed:.4%}`",
        f"- **Cause Removed:** `{pir.cause_removed_at or 'unverified'}`",
        f"- **Symptom Resolved:** `{pir.symptom_resolved_at or 'unverified'}`",
        f"- **Closed:** `{pir.closed_at or 'open'}` by `{pir.closed_by or 'n/a'}`",
        "",
        "## Summary",
        pir.summary,
        "",
        "## Root Cause & Attribution",
    ]
    if pir.root_cause:
        lines.append(
            f"- **Failure Mode:** `{pir.root_cause.get('failure_mode')}` | "
            f"**Target:** `{pir.root_cause.get('mesh_object_id')}` | "
            f"**Field:** `{pir.root_cause.get('field')}`"
        )
        lines.append(f"- **Rationale:** {pir.root_cause.get('rationale')}")
        lines.append(f"- **Supporting Evidence Items:** {pir.evidence_count}")
    else:
        lines.append("- No causal attribution confirmed.")

    lines.extend(["", "## Blast Radius"])
    if pir.blast_radius:
        for br in pir.blast_radius:
            lines.append(
                f"- `{br.get('service_id')}` route=`{br.get('route')}` "
                f"merchant=`{br.get('merchant_id') or 'all'}` "
                f"requests={br.get('user_visible_requests')} "
                f"error_rate={float(br.get('user_visible_error_rate', 0)):.2%}"
            )
    else:
        lines.append("- No user-visible blast radius recorded.")

    lines.extend(["", "## Remediation Actions"])
    if pir.remediation_actions:
        for act in pir.remediation_actions:
            lines.append(
                f"- `{act.get('id')}` (`{act.get('ladder_level')}` on `{act.get('target_mesh_object_id')}`): "
                f"**{act.get('execution_state')}**"
            )
    else:
        lines.append("- No remediation actions executed.")

    lines.extend(["", "## Timeline"])
    if pir.timeline:
        for entry in pir.timeline:
            lines.append(f"- `{entry.occurred_at}` **{entry.event_type}** ({entry.actor}): {entry.note}")
    else:
        lines.append("- No timeline events recorded.")

    lines.extend(["", "## Follow-Up Actions"])
    for item in pir.follow_up_actions:
        lines.append(f"- {item}")

    return "\n".join(lines) + "\n"
