from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.models import IdempotencyClass, LadderLevel


class RemediationActionCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    step_order: int = Field(ge=1)
    ladder_level: LadderLevel
    target_mesh_object_id: str | None = Field(default=None, max_length=128)
    idempotency_class: IdempotencyClass
    reversibility_assessment: str = Field(min_length=1)
    blast_radius_scope: str = Field(min_length=1, max_length=128)
    requires_approval: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class RemediationActionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    plan_id: str
    step_order: int
    ladder_level: LadderLevel
    target_mesh_object_id: str | None
    idempotency_class: IdempotencyClass
    reversibility_assessment: str
    blast_radius_scope: str
    requires_approval: bool
    refused_by_guard: str | None
    refusal_reason: str | None
    execution_state: Literal[
        "proposed", "held", "queued", "executed", "compensated", "failed", "refused"
    ]
    params: dict[str, Any]
    outcome: dict[str, Any] | None
    executed_at: datetime | None


class RemediationPlanCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    created_by: str = Field(min_length=1, max_length=128)
    actions: list[RemediationActionCreate] = Field(min_length=1)


class RemediationPlanApproval(BaseModel):
    decision: Literal["approved", "rejected", "escalated"]
    actor: str = Field(min_length=1, max_length=128)
    role: str = Field(min_length=1, max_length=64)
    rationale: str = Field(min_length=1)
    edited_action_id: str | None = Field(default=None, max_length=64)
    edited_ladder_level: LadderLevel | None = None
    edited_params: dict[str, Any] | None = None


class RemediationPlanRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    incident_id: str
    approval_state: Literal["pending", "approved", "rejected", "escalated", "not_required"]
    approved_by: str | None
    approved_role: str | None
    approval_rationale: str | None
    approved_at: datetime | None
    created_by: str
    created_at: datetime
    actions: list[RemediationActionRead] = Field(default_factory=list)


class ActionExecuteRequest(BaseModel):
    plan_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64)
    action: LadderLevel
    target: str = Field(min_length=1, max_length=128)
    actor: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)
    dry_run: bool = False


class IdempotencyKeyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    action_id: str
    response_status: int
    response_body: dict[str, Any]
    replay_count: int
    created_at: datetime
