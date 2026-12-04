from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    SEV_1 = "SEV-1"
    SEV_2 = "SEV-2"
    SEV_3 = "SEV-3"
    UNATTRIBUTED = "UNATTRIBUTED"


class IncidentStatus(StrEnum):
    DETECTED = "DETECTED"
    ATTRIBUTING = "ATTRIBUTING"
    ATTRIBUTED = "ATTRIBUTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


class LadderLevel(StrEnum):
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    REFRESH = "refresh"
    CIRCUIT_BREAK = "circuit_break"
    FALL_BACK = "fall_back"
    ROLL_BACK = "roll_back"
    QUARANTINE = "quarantine"
    ESCALATE = "escalate"


class IdempotencyClass(StrEnum):
    IDEMPOTENT = "idempotent"
    NON_IDEMPOTENT = "non_idempotent"
    IRREVERSIBLE = "irreversible"


class AutonomyLevel(StrEnum):
    L0_OBSERVE = "L0"
    L1_SUGGEST = "L1"
    L2_ACT_WITH_APPROVAL = "L2"
    L3_ACT_WITHIN_GUARDRAILS = "L3"


@dataclass(frozen=True)
class RequestObservation:
    id: str
    timestamp: datetime
    route: str
    service: str
    outcome: str
    attempt_number: int
    is_canary: bool
    mesh_rejected: bool
    latency_ms: float
    merchant_id: str | None = None


@dataclass(frozen=True)
class MetricSeries:
    id: str
    name: str
    labels: dict[str, str]
    window_start: datetime
    window_end: datetime
    value: float
    exemplar_trace_id: str | None = None


@dataclass(frozen=True)
class LogLine:
    id: str
    timestamp: datetime
    service: str
    level: str
    message: str
    trace_id: str | None = None
    request_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TraceSpan:
    id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    service: str
    span_kind: str
    status_code: int
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConfigRevision:
    id: str
    repository: str
    path: str
    object_kind: str
    object_name: str
    field: str
    previous_value: str
    current_value: str
    commit_sha: str
    author: str
    committed_at: datetime
    message: str
    is_emergency: bool = False
    source_type: str = "git"
    actor_type: str = "human"
    merged_at: datetime | None = None
    synced_at: datetime | None = None
