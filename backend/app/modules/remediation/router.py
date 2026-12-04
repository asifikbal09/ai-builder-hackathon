"""Remediation, Safety Chain, Verification & Closure REST API (R4-R6, R11-R12)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db.session import SessionDep
from app.domain.models import LadderLevel
from app.modules.incidents.schemas import IncidentRead
from app.modules.remediation.schemas import (
    RemediationActionCreate,
    RemediationPlanApproval,
    RemediationPlanRead,
)
from app.modules.remediation.service import (
    close_incident_human_only,
    create_remediation_plan,
    decide_plan_approval,
    execute_remediation_action,
    list_incident_plans,
    record_recovery_verification,
)

router = APIRouter(tags=["remediation"])


class ProposePlanRequest(BaseModel):
    plan_id: str | None = Field(default=None, max_length=64)
    created_by: str = Field(default="cha-bagan-planner", min_length=1, max_length=128)
    actions: list[RemediationActionCreate] | None = None


class ApprovalRequest(RemediationPlanApproval):
    plan_id: str | None = Field(default=None, max_length=64)


class ExecuteActionBody(BaseModel):
    plan_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64)
    action: LadderLevel
    target: str = Field(min_length=1, max_length=128)
    actor: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)
    dry_run: bool = False
    is_direct_patch: bool = False
    simulate_saga_failure: bool = False


class VerificationRequest(BaseModel):
    cause_removed: bool
    symptom_resolved: bool
    post_sli: float | None = Field(default=None, ge=0.0, le=1.0)
    actor: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=1)
    return_to_planning: bool = False


class ClosureRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=128)
    actor_type: Literal["human", "bot", "service_account"] = "human"
    note: str = Field(min_length=1)
    error_budget_consumed: Decimal | None = Field(default=None, ge=Decimal(0))


@router.post("/incidents/{incident_id}/plans", response_model=RemediationPlanRead, status_code=201)
async def propose_plan(
    incident_id: str,
    body: ProposePlanRequest,
    session: SessionDep,
) -> RemediationPlanRead:
    plan = await create_remediation_plan(
        session,
        incident_id=incident_id,
        created_by=body.created_by,
        plan_id=body.plan_id,
        explicit_actions=body.actions,
    )
    return RemediationPlanRead.model_validate(plan)


@router.get("/incidents/{incident_id}/plans", response_model=list[RemediationPlanRead])
async def get_plans(
    incident_id: str,
    session: SessionDep,
) -> list[RemediationPlanRead]:
    plans = await list_incident_plans(session, incident_id)
    return [RemediationPlanRead.model_validate(p) for p in plans]


@router.post("/incidents/{incident_id}/approvals", response_model=RemediationPlanRead)
async def submit_approval(
    incident_id: str,
    body: ApprovalRequest,
    session: SessionDep,
) -> RemediationPlanRead:
    plan = await decide_plan_approval(
        session,
        incident_id=incident_id,
        decision=body,
        plan_id=body.plan_id,
    )
    return RemediationPlanRead.model_validate(plan)


@router.post("/incidents/{incident_id}/actions")
async def execute_action(
    incident_id: str,
    body: ExecuteActionBody,
    session: SessionDep,
) -> JSONResponse:
    status_code, payload = await execute_remediation_action(
        session,
        incident_id=incident_id,
        plan_id=body.plan_id,
        action_id=body.action_id,
        target=body.target,
        actor=body.actor,
        idempotency_key=body.idempotency_key,
        dry_run=body.dry_run,
        is_direct_patch=body.is_direct_patch,
        simulate_saga_failure=body.simulate_saga_failure,
    )
    return JSONResponse(status_code=status_code, content=payload)


@router.post("/incidents/{incident_id}/verification")
async def verify_recovery(
    incident_id: str,
    body: VerificationRequest,
    session: SessionDep,
) -> dict[str, Any]:
    res = await record_recovery_verification(
        session,
        incident_id=incident_id,
        cause_removed=body.cause_removed,
        symptom_resolved=body.symptom_resolved,
        post_sli=body.post_sli,
        actor=body.actor,
        note=body.note,
        return_to_planning=body.return_to_planning,
    )
    return {
        "incident": IncidentRead.model_validate(res["incident"]).model_dump(mode="json"),
        "cause_removed": res["cause_removed"],
        "symptom_resolved": res["symptom_resolved"],
        "fully_verified": res["fully_verified"],
        "summary": res["summary"],
    }


@router.post("/incidents/{incident_id}/closure", response_model=IncidentRead)
async def close_incident(
    incident_id: str,
    body: ClosureRequest,
    session: SessionDep,
) -> IncidentRead:
    inc = await close_incident_human_only(
        session,
        incident_id=incident_id,
        actor=body.actor,
        actor_type=body.actor_type,
        note=body.note,
        error_budget_consumed=body.error_budget_consumed,
    )
    return IncidentRead.model_validate(inc)
