import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.models import AutonomyLevel, IncidentStatus, Severity


class AttributionEvidenceCreate(BaseModel):
    evidence_type: Literal["metric", "log", "trace", "change_event", "gap"]
    evidence_ref_id: str = Field(min_length=1, max_length=128)
    query_expr: str | None = None
    summary: str = Field(min_length=1)


class AttributionEvidenceRead(AttributionEvidenceCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attribution_id: uuid.UUID


class IncidentAttributionCreate(BaseModel):
    mesh_object_id: str | None = Field(default=None, max_length=128)
    change_event_id: str | None = Field(default=None, max_length=64)
    field: str | None = Field(default=None, max_length=256)
    previous_value: str | None = None
    current_value: str | None = None
    failure_mode: str = Field(min_length=1, max_length=64)
    rank: int = Field(default=1, ge=1)
    status: Literal["proposed", "confirmed", "ruled_out", "declined", "corrected"] = "proposed"
    rationale: str = Field(min_length=1)
    actor: str = Field(min_length=1, max_length=128)
    evidence: list[AttributionEvidenceCreate] = Field(default_factory=list)


class IncidentAttributionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: str
    mesh_object_id: str | None
    change_event_id: str | None
    field: str | None
    previous_value: str | None
    current_value: str | None
    failure_mode: str
    rank: int
    status: Literal["proposed", "confirmed", "ruled_out", "declined", "corrected"]
    rationale: str
    actor: str
    created_at: datetime
    evidence: list[AttributionEvidenceRead] = Field(default_factory=list)


class IncidentBlastRadiusCreate(BaseModel):
    service_id: str = Field(min_length=1, max_length=64)
    route: str | None = Field(default=None, max_length=256)
    pod_name: str | None = Field(default=None, max_length=128)
    merchant_id: str | None = Field(default=None, max_length=64)
    user_visible_requests: int = Field(default=0, ge=0)
    user_visible_error_rate: Decimal = Field(default=Decimal(0), ge=Decimal(0), le=Decimal(1))


class IncidentBlastRadiusRead(IncidentBlastRadiusCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: str


class IncidentCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    service_id: str = Field(min_length=1, max_length=64)
    parent_incident_id: str | None = Field(default=None, max_length=64)
    summary: str = Field(min_length=1)
    severity: Severity = Severity.UNATTRIBUTED
    severity_reason: str = Field(min_length=1)
    autonomy_level: AutonomyLevel = AutonomyLevel.L2_ACT_WITH_APPROVAL


class IncidentPatch(BaseModel):
    severity: Severity | None = None
    severity_reason: str | None = Field(default=None, min_length=1)
    status: IncidentStatus | None = None
    autonomy_level: AutonomyLevel | None = None
    actor: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1)


class AttributionDecisionRequest(BaseModel):
    decision: Literal["confirm", "correct", "decline"]
    attribution_id: uuid.UUID | None = None
    mesh_object_id: str | None = Field(default=None, max_length=128)
    change_event_id: str | None = Field(default=None, max_length=64)
    field: str | None = Field(default=None, max_length=256)
    previous_value: str | None = None
    current_value: str | None = None
    failure_mode: str | None = Field(default=None, min_length=1, max_length=64)
    actor: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1)


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    service_id: str
    parent_incident_id: str | None
    summary: str
    status: IncidentStatus
    processing_state: str
    severity: Severity
    severity_reason: str
    autonomy_level: AutonomyLevel
    error_budget_consumed: Decimal
    retry_amplification_factor: Decimal | None
    internal_error_rate: Decimal | None
    user_visible_error_rate: Decimal | None
    cause_removed_at: datetime | None
    symptom_resolved_at: datetime | None
    closed_at: datetime | None
    closed_by: str | None
    created_at: datetime
    updated_at: datetime
    attributions: list[IncidentAttributionRead] = Field(default_factory=list)
    blast_radius: list[IncidentBlastRadiusRead] = Field(default_factory=list)
