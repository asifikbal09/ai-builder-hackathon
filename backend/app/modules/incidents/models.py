import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class Incident(TimestampMixin, Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DETECTED','ATTRIBUTING','ATTRIBUTED','NEEDS_REVIEW','PLANNING',"
            "'AWAITING_APPROVAL','EXECUTING','VERIFYING','RESOLVED','ESCALATED')",
            name="ck_incidents_status",
        ),
        CheckConstraint(
            "severity IN ('SEV-1','SEV-2','SEV-3','UNATTRIBUTED')",
            name="ck_incidents_severity",
        ),
        CheckConstraint(
            "autonomy_level IN ('L0','L1','L2','L3')",
            name="ck_incidents_autonomy_level",
        ),
        CheckConstraint(
            "error_budget_consumed >= 0",
            name="ck_incidents_budget_non_neg",
        ),
        Index("ix_incidents_status_severity", "status", "severity"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    parent_incident_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="DETECTED")
    processing_state: Mapped[str] = mapped_column(String(32), nullable=False, default="idle")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="UNATTRIBUTED")
    severity_reason: Mapped[str] = mapped_column(Text, nullable=False)
    autonomy_level: Mapped[str] = mapped_column(String(8), nullable=False, default="L2")
    error_budget_consumed: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, default=Decimal(0)
    )
    retry_amplification_factor: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    internal_error_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 6), nullable=True)
    user_visible_error_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 6), nullable=True)
    cause_removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    symptom_resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    attributions: Mapped[list["IncidentAttribution"]] = relationship(
        back_populates="incident",
        cascade="all, delete-orphan",
        order_by="IncidentAttribution.rank",
    )
    blast_radius: Mapped[list["IncidentBlastRadius"]] = relationship(
        back_populates="incident",
        cascade="all, delete-orphan",
    )


class IncidentAttribution(Base):
    __tablename__ = "incident_attributions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('proposed','confirmed','ruled_out','declined','corrected')",
            name="ck_incident_attributions_status",
        ),
        CheckConstraint("rank >= 1", name="ck_incident_attributions_rank_pos"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mesh_object_id: Mapped[str | None] = mapped_column(
        String(128), ForeignKey("mesh_objects.id", ondelete="SET NULL"), nullable=True
    )
    change_event_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("change_events.id", ondelete="SET NULL"), nullable=True
    )
    field: Mapped[str | None] = mapped_column(String(256), nullable=True)
    previous_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_mode: Mapped[str] = mapped_column(String(64), nullable=False)
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="proposed")
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    incident: Mapped["Incident"] = relationship(back_populates="attributions")
    evidence: Mapped[list["AttributionEvidence"]] = relationship(
        back_populates="attribution",
        cascade="all, delete-orphan",
    )


class AttributionEvidence(Base):
    __tablename__ = "attribution_evidence"
    __table_args__ = (
        CheckConstraint(
            "evidence_type IN ('metric','log','trace','change_event','gap')",
            name="ck_attribution_evidence_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    attribution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incident_attributions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    evidence_type: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_ref_id: Mapped[str] = mapped_column(String(128), nullable=False)
    query_expr: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)

    attribution: Mapped["IncidentAttribution"] = relationship(back_populates="evidence")


class IncidentBlastRadius(Base):
    __tablename__ = "incident_blast_radius"
    __table_args__ = (
        CheckConstraint("user_visible_requests >= 0", name="ck_blast_radius_req_non_neg"),
        CheckConstraint(
            "user_visible_error_rate >= 0 AND user_visible_error_rate <= 1",
            name="ck_blast_radius_err_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    service_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("services.id", ondelete="RESTRICT"), nullable=False
    )
    route: Mapped[str | None] = mapped_column(String(256), nullable=True)
    pod_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    merchant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_visible_requests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    user_visible_error_rate: Mapped[Decimal] = mapped_column(
        Numeric(8, 6), nullable=False, default=Decimal(0)
    )

    incident: Mapped["Incident"] = relationship(back_populates="blast_radius")
