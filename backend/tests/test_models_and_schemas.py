"""Tests for 3NF SQLAlchemy metadata alignment and Pydantic validation."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

import app.db.all_models  # noqa: F401
from app.db.base import Base
from app.domain.models import LadderLevel
from app.modules.catalog.schemas import SloBurnTierSchema, SloConfigCreate
from app.modules.remediation.schemas import ActionExecuteRequest

EXPECTED_TABLES = {
    "services",
    "mesh_objects",
    "slo_configs",
    "slo_burn_tiers",
    "change_events",
    "incidents",
    "incident_attributions",
    "attribution_evidence",
    "incident_blast_radius",
    "remediation_plans",
    "remediation_actions",
    "idempotency_keys",
    "history_events",
    "outbox_events",
    "agent_trajectories",
    "operator_corrections",
    "system_controls",
}


def test_all_3nf_tables_registered_with_expected_fks() -> None:
    actual_tables = set(Base.metadata.tables.keys())
    assert actual_tables == EXPECTED_TABLES

    # Key 3NF foreign-key relations
    assert {fk.column.table.name for fk in Base.metadata.tables["slo_burn_tiers"].foreign_keys} == {
        "slo_configs"
    }
    assert {
        fk.column.table.name for fk in Base.metadata.tables["remediation_actions"].foreign_keys
    } == {"remediation_plans", "mesh_objects"}
    assert {
        fk.column.table.name for fk in Base.metadata.tables["attribution_evidence"].foreign_keys
    } == {"incident_attributions"}


def test_slo_pydantic_validation() -> None:
    tier = SloBurnTierSchema(
        tier=1, long_window_minutes=60, short_window_minutes=5, burn_rate_threshold=Decimal("14.4")
    )
    cfg = SloConfigCreate(service_id="payments-api", objective=Decimal("0.999"), burn_tiers=[tier])
    assert cfg.objective == Decimal("0.999")

    with pytest.raises(ValidationError):
        SloBurnTierSchema(
            tier=1,
            long_window_minutes=5,
            short_window_minutes=60,
            burn_rate_threshold=Decimal("14.4"),
        )

    with pytest.raises(ValidationError):
        SloConfigCreate(service_id="payments-api", objective=Decimal("1.0"), burn_tiers=[tier])


def test_action_execute_request_validation() -> None:
    req = ActionExecuteRequest(
        plan_id="PLAN-009",
        action_id="ACT-003",
        action=LadderLevel.ROLL_BACK,
        target="DestinationRule/ledger-service",
        actor="auto-agent",
        idempotency_key="revert-ledger-maxconn",
    )
    assert req.action == LadderLevel.ROLL_BACK

    with pytest.raises(ValidationError):
        ActionExecuteRequest(
            plan_id="PLAN-009",
            action_id="ACT-003",
            action="invalid_action",  # type: ignore[arg-type]
            target="DestinationRule/ledger-service",
            actor="auto-agent",
            idempotency_key="revert-ledger-maxconn",
        )
