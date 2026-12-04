import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ServiceBase(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    owning_team: str = Field(min_length=1, max_length=64)
    is_edge_path: bool = False
    notes: str | None = None


class ServiceRead(ServiceBase):
    model_config = ConfigDict(from_attributes=True)


class MeshObjectBase(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    object_kind: str = Field(min_length=1, max_length=64)
    object_name: str = Field(min_length=1, max_length=128)
    service_id: str = Field(min_length=1, max_length=64)
    repository: str = Field(min_length=1, max_length=128)
    manifest_path: str = Field(min_length=1, max_length=256)
    self_heal_enabled: bool = False
    controller_name: str | None = Field(default=None, max_length=64)


class MeshObjectRead(MeshObjectBase):
    model_config = ConfigDict(from_attributes=True)


class SloBurnTierSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tier: int = Field(ge=1, le=4)
    long_window_minutes: int = Field(gt=0)
    short_window_minutes: int = Field(gt=0)
    burn_rate_threshold: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def validate_windows(self) -> "SloBurnTierSchema":
        if self.long_window_minutes <= self.short_window_minutes:
            raise ValueError("long_window_minutes must be greater than short_window_minutes")
        return self


class SloConfigCreate(BaseModel):
    service_id: str = Field(min_length=1, max_length=64)
    objective: Decimal = Field(gt=Decimal(0), lt=Decimal(1))
    window_days: int = Field(default=30, gt=0)
    latency_p99_threshold_ms: int | None = Field(default=None, gt=0)
    exclude_canary: bool = True
    exclude_mesh_rejected: bool = True
    exclude_retries: bool = True
    budgeting_method: Literal["occurrences", "timeslices"] = "occurrences"
    low_traffic_min_requests: int = Field(default=100, ge=0)
    burn_tiers: list[SloBurnTierSchema] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_unique_tiers(self) -> "SloConfigCreate":
        tiers = [t.tier for t in self.burn_tiers]
        if len(tiers) != len(set(tiers)):
            raise ValueError("burn_tiers must not contain duplicate tier numbers")
        return self


class SloConfigUpdate(BaseModel):
    objective: Decimal | None = Field(default=None, gt=Decimal(0), lt=Decimal(1))
    window_days: int | None = Field(default=None, gt=0)
    latency_p99_threshold_ms: int | None = Field(default=None, gt=0)
    exclude_canary: bool | None = None
    exclude_mesh_rejected: bool | None = None
    exclude_retries: bool | None = None
    budgeting_method: Literal["occurrences", "timeslices"] | None = None
    low_traffic_min_requests: int | None = Field(default=None, ge=0)
    burn_tiers: list[SloBurnTierSchema] | None = Field(default=None, min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_unique_tiers(self) -> "SloConfigUpdate":
        if self.burn_tiers is not None:
            tiers = [t.tier for t in self.burn_tiers]
            if len(tiers) != len(set(tiers)):
                raise ValueError("burn_tiers must not contain duplicate tier numbers")
        return self


class SloConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    service_id: str
    objective: Decimal
    window_days: int
    latency_p99_threshold_ms: int | None
    exclude_canary: bool
    exclude_mesh_rejected: bool
    exclude_retries: bool
    budgeting_method: Literal["occurrences", "timeslices"]
    low_traffic_min_requests: int
    updated_at: datetime
    burn_tiers: list[SloBurnTierSchema]


class ChangeEventCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    source_type: Literal["git", "gitops", "k8s_audit", "feature_flag"] = "git"
    mesh_object_id: str | None = Field(default=None, max_length=128)
    raw_target_ref: str | None = Field(default=None, max_length=256)
    field: str = Field(min_length=1, max_length=256)
    previous_value: str
    current_value: str
    commit_sha: str | None = Field(default=None, max_length=64)
    author: str = Field(min_length=1, max_length=128)
    actor_type: Literal["human", "merger", "bot", "service_account"] = "human"
    committed_at: datetime
    merged_at: datetime | None = None
    synced_at: datetime | None = None
    message: str = Field(min_length=1)
    is_emergency: bool = False
    emergency_change_record_id: str | None = Field(default=None, max_length=64)


class ChangeEventRead(ChangeEventCreate):
    model_config = ConfigDict(from_attributes=True)
