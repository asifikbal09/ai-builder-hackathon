from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RemediationPlan(Base):
    __tablename__ = "remediation_plans"
    __table_args__ = (
        CheckConstraint(
            "approval_state IN ('pending','approved','rejected','escalated','not_required')",
            name="ck_remediation_plans_approval_state",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    approval_state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approval_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    actions: Mapped[list["RemediationAction"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="RemediationAction.step_order",
    )


class RemediationAction(Base):
    __tablename__ = "remediation_actions"
    __table_args__ = (
        UniqueConstraint("plan_id", "step_order", name="uq_remediation_actions_plan_step"),
        CheckConstraint("step_order >= 1", name="ck_remediation_actions_step_pos"),
        CheckConstraint(
            "ladder_level IN ('retry_with_backoff','refresh','circuit_break',"
            "'fall_back','roll_back','quarantine','escalate')",
            name="ck_remediation_actions_ladder_level",
        ),
        CheckConstraint(
            "idempotency_class IN ('idempotent','non_idempotent','irreversible')",
            name="ck_remediation_actions_idempotency_class",
        ),
        CheckConstraint(
            "execution_state IN ('proposed','held','queued','executed','compensated',"
            "'failed','refused')",
            name="ck_remediation_actions_execution_state",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("remediation_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_order: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    ladder_level: Mapped[str] = mapped_column(String(32), nullable=False)
    target_mesh_object_id: Mapped[str | None] = mapped_column(
        String(128), ForeignKey("mesh_objects.id", ondelete="SET NULL"), nullable=True
    )
    idempotency_class: Mapped[str] = mapped_column(String(24), nullable=False)
    reversibility_assessment: Mapped[str] = mapped_column(Text, nullable=False)
    blast_radius_scope: Mapped[str] = mapped_column(String(128), nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    refused_by_guard: Mapped[str | None] = mapped_column(String(64), nullable=True)
    refusal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_state: Mapped[str] = mapped_column(String(24), nullable=False, default="proposed")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    plan: Mapped["RemediationPlan"] = relationship(back_populates="actions")


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        CheckConstraint("replay_count >= 0", name="ck_idempotency_keys_replay_non_neg"),
    )

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    action_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("remediation_actions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    response_status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    replay_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
