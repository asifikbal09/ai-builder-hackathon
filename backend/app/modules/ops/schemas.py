import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class HistoryEventCreate(BaseModel):
    entity_type: Literal["incident", "plan", "action"]
    entity_id: str = Field(min_length=1, max_length=64)
    event_type: str = Field(min_length=1, max_length=48)
    actor: str = Field(min_length=1, max_length=128)
    actor_role: str | None = Field(default=None, max_length=64)
    note: str = Field(min_length=1)
    payload: dict[str, Any] | None = None
    occurred_at: datetime | None = None


class HistoryEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    entity_type: Literal["incident", "plan", "action"]
    entity_id: str
    event_type: str
    actor: str
    actor_role: str | None
    note: str
    payload: dict[str, Any] | None
    occurred_at: datetime


class OutboxEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    aggregate_id: str
    topic: str
    payload: dict[str, Any]
    status: Literal["pending", "dispatched", "failed"]
    attempts: int
    created_at: datetime
    dispatched_at: datetime | None


class AgentTrajectoryCreate(BaseModel):
    incident_id: str = Field(min_length=1, max_length=64)
    step_number: int = Field(ge=1)
    agent_role: Literal["triage", "attribution", "planner", "verifier"]
    input_digest: str = Field(min_length=1, max_length=128)
    reasoning_summary: str = Field(min_length=1)
    tool_name: str | None = Field(default=None, max_length=64)
    tool_args: dict[str, Any] | None = None
    tool_result: dict[str, Any] | None = None
    guardrail_decision: Literal[
        "allow", "flag_injection", "reject_output", "budget_breach", "policy_deny"
    ] = "allow"
    guardrail_detail: str | None = None
    duration_ms: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)


class AgentTrajectoryRead(AgentTrajectoryCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime


class OperatorCorrectionCreate(BaseModel):
    incident_id: str = Field(min_length=1, max_length=64)
    correction_type: Literal["attribution", "plan", "severity"]
    original_value: dict[str, Any]
    corrected_value: dict[str, Any]
    rationale: str = Field(min_length=1)
    actor: str = Field(min_length=1, max_length=128)


class OperatorCorrectionRead(OperatorCorrectionCreate):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime


class SystemControlUpdate(BaseModel):
    is_enabled: bool
    updated_by: str = Field(min_length=1, max_length=128)
    reason: str | None = None


class SystemControlRead(SystemControlUpdate):
    model_config = ConfigDict(from_attributes=True)

    key: str
    updated_at: datetime
