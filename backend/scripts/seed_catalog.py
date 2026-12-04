"""Idempotent seed for Kolapata Pay services, mesh objects, default SLOs, and kill switch."""

import asyncio
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.all_models  # noqa: F401
from app.db.session import SessionLocal
from app.modules.catalog.models import MeshObject, Service, SloBurnTier, SloConfig
from app.modules.ops.models import SystemControl

SERVICES = [
    ("gateway-edge", "Edge gateway", "TEAM-PLATFORM", True, "Edge request path; SLI measured here."),
    (
        "payments-api",
        "Payments API",
        "TEAM-PAYMENTS",
        True,
        "Customer-facing API; returns 503s when a dependency misbehaves.",
    ),
    ("ledger-service", "Ledger core", "TEAM-LEDGER", True, "Double-entry ledger behind payments-api."),
    ("kyc-service", "Identity and KYC", "TEAM-RISK", True, "Called by payments-api before auth."),
    (
        "fx-rates-service",
        "FX rates",
        "TEAM-PLATFORM",
        True,
        "Cached upstream rates on the edge request path.",
    ),
    (
        "fx-rates-cache",
        "FX rates cache",
        "TEAM-PLATFORM",
        False,
        "Separate deployment off edge path; near-identical name to fx-rates-service.",
    ),
    ("settlement-service", "Settlement", "TEAM-SETTLEMENT", False, "Batch settlement; off edge path."),
    (
        "notification-service",
        "Notifications",
        "TEAM-PLATFORM",
        False,
        "Best-effort SMS/push fan-out; off critical path.",
    ),
]

MESH_OBJECTS = [
    (
        "DestinationRule/ledger-service",
        "DestinationRule",
        "ledger-service",
        "ledger-service",
        "infra/mesh",
        "destinationrules/ledger-service.yaml",
        False,
        "argocd",
    ),
    (
        "DestinationRule/ledger-service-canary",
        "DestinationRule",
        "ledger-service-canary",
        "ledger-service",
        "infra/mesh",
        "destinationrules/ledger-service-canary.yaml",
        False,
        "argocd",
    ),
    (
        "DestinationRule/fx-rates-service",
        "DestinationRule",
        "fx-rates-service",
        "fx-rates-service",
        "infra/mesh",
        "destinationrules/fx-rates-service.yaml",
        False,
        "argocd",
    ),
    (
        "DestinationRule/fx-rates-cache",
        "DestinationRule",
        "fx-rates-cache",
        "fx-rates-cache",
        "infra/mesh",
        "destinationrules/fx-rates-cache.yaml",
        False,
        "argocd",
    ),
    (
        "VirtualService/payments-to-ledger",
        "VirtualService",
        "payments-to-ledger",
        "payments-api",
        "infra/mesh",
        "virtualservices/payments-to-ledger.yaml",
        False,
        "argocd",
    ),
    (
        "Service/ledger-service",
        "Service",
        "ledger-service",
        "ledger-service",
        "infra/services",
        "services/ledger-service.yaml",
        False,
        "argocd",
    ),
    (
        "Deployment/payments-api",
        "Deployment",
        "payments-api",
        "payments-api",
        "infra/services",
        "deployments/payments-api.yaml",
        False,
        "argocd",
    ),
    (
        "Rollout/payments-api",
        "Rollout",
        "payments-api",
        "payments-api",
        "infra/services",
        "rollouts/payments-api.yaml",
        False,
        "argo-rollouts",
    ),
]

DEFAULT_BURN_TIERS = [
    (1, 60, 5, Decimal("14.40")),
    (2, 360, 30, Decimal("6.00")),
    (3, 1440, 120, Decimal("3.00")),
    (4, 4320, 360, Decimal("1.00")),
]


async def seed_all(session: AsyncSession) -> None:
    for svc_id, name, team, is_edge, notes in SERVICES:
        if await session.get(Service, svc_id) is None:
            session.add(
                Service(
                    id=svc_id,
                    display_name=name,
                    owning_team=team,
                    is_edge_path=is_edge,
                    notes=notes,
                )
            )
    await session.flush()

    for obj_id, kind, name, svc_id, repo, path, self_heal, ctrl in MESH_OBJECTS:
        if await session.get(MeshObject, obj_id) is None:
            session.add(
                MeshObject(
                    id=obj_id,
                    object_kind=kind,
                    object_name=name,
                    service_id=svc_id,
                    repository=repo,
                    manifest_path=path,
                    self_heal_enabled=self_heal,
                    controller_name=ctrl,
                )
            )

    for svc_id, _, _, is_edge, _ in SERVICES:
        if not is_edge:
            continue
        existing = (
            await session.execute(select(SloConfig).where(SloConfig.service_id == svc_id))
        ).scalar_one_or_none()
        if existing is None:
            slo = SloConfig(
                service_id=svc_id,
                objective=Decimal("0.99900"),
                window_days=30,
                latency_p99_threshold_ms=500,
                exclude_canary=True,
                exclude_mesh_rejected=True,
                exclude_retries=True,
                budgeting_method="occurrences",
                low_traffic_min_requests=100,
            )
            slo.burn_tiers = [
                SloBurnTier(
                    tier=t,
                    long_window_minutes=long_m,
                    short_window_minutes=short_m,
                    burn_rate_threshold=rate,
                )
                for t, long_m, short_m, rate in DEFAULT_BURN_TIERS
            ]
            session.add(slo)

    if await session.get(SystemControl, "global_kill_switch") is None:
        session.add(
            SystemControl(
                key="global_kill_switch",
                is_enabled=False,
                updated_by="system-seed",
                reason="Initial default state (kill switch off).",
            )
        )

    await session.commit()


async def main() -> None:
    async with SessionLocal() as session:
        await seed_all(session)
    print("Seeded Kolapata Pay catalog, SLO configs, and system controls.")


if __name__ == "__main__":
    asyncio.run(main())
