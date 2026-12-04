import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Service(Base):
    __tablename__ = "services"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    owning_team: Mapped[str] = mapped_column(String(64), nullable=False)
    is_edge_path: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    slo_config: Mapped["SloConfig | None"] = relationship(
        back_populates="service", uselist=False, cascade="all, delete-orphan"
    )
    mesh_objects: Mapped[list["MeshObject"]] = relationship(back_populates="service")


class MeshObject(Base):
    __tablename__ = "mesh_objects"
    __table_args__ = (
        UniqueConstraint("object_kind", "object_name", name="uq_mesh_objects_kind_name"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    object_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    object_name: Mapped[str] = mapped_column(String(128), nullable=False)
    service_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    repository: Mapped[str] = mapped_column(String(128), nullable=False)
    manifest_path: Mapped[str] = mapped_column(String(256), nullable=False)
    self_heal_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    controller_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    service: Mapped["Service"] = relationship(back_populates="mesh_objects")
    change_events: Mapped[list["ChangeEvent"]] = relationship(back_populates="mesh_object")


class SloConfig(Base):
    __tablename__ = "slo_configs"
    __table_args__ = (
        CheckConstraint("objective > 0 AND objective < 1", name="ck_slo_configs_objective_range"),
        CheckConstraint("window_days > 0", name="ck_slo_configs_window_days_pos"),
        CheckConstraint(
            "budgeting_method IN ('occurrences', 'timeslices')",
            name="ck_slo_configs_budgeting_method",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    service_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("services.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    objective: Mapped[Decimal] = mapped_column(Numeric(6, 5), nullable=False)
    window_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    latency_p99_threshold_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exclude_canary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    exclude_mesh_rejected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    exclude_retries: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    budgeting_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default="occurrences"
    )
    low_traffic_min_requests: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    service: Mapped["Service"] = relationship(back_populates="slo_config")
    burn_tiers: Mapped[list["SloBurnTier"]] = relationship(
        back_populates="slo_config",
        cascade="all, delete-orphan",
        order_by="SloBurnTier.tier",
    )


class SloBurnTier(Base):
    __tablename__ = "slo_burn_tiers"
    __table_args__ = (
        CheckConstraint("tier BETWEEN 1 AND 4", name="ck_slo_burn_tiers_tier_range"),
        CheckConstraint("long_window_minutes > short_window_minutes", name="ck_slo_burn_tiers_win"),
        CheckConstraint("burn_rate_threshold > 0", name="ck_slo_burn_tiers_rate_pos"),
    )

    slo_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slo_configs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tier: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    long_window_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    short_window_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    burn_rate_threshold: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)

    slo_config: Mapped["SloConfig"] = relationship(back_populates="burn_tiers")


class ChangeEvent(Base):
    __tablename__ = "change_events"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('git', 'gitops', 'k8s_audit', 'feature_flag')",
            name="ck_change_events_source_type",
        ),
        CheckConstraint(
            "actor_type IN ('human', 'merger', 'bot', 'service_account')",
            name="ck_change_events_actor_type",
        ),
        Index("ix_change_events_committed_at", "committed_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="git")
    mesh_object_id: Mapped[str | None] = mapped_column(
        String(128), ForeignKey("mesh_objects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    raw_target_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    field: Mapped[str] = mapped_column(String(256), nullable=False)
    previous_value: Mapped[str] = mapped_column(Text, nullable=False)
    current_value: Mapped[str] = mapped_column(Text, nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    author: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, default="human")
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_emergency: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    emergency_change_record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    mesh_object: Mapped["MeshObject | None"] = relationship(back_populates="change_events")
