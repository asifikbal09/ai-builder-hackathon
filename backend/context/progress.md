# CHA-BAGAN OPS AI — Project Progress

**Scope:** Part I + Part II (R1–R17, Scenarios A–R, Hexagonal Architecture + 10 Patterns, 5 ADRs + C4)

## Completed

### 0. Initial Project Scaffold

- FastAPI + Async SQLAlchemy + Alembic + pgvector (`cha_bagan_ops` schema) + Next.js + Docker Compose.
- Pure Hexagonal domain core (`backend/app/domain/models.py`, `backend/app/domain/ports.py`) enforced by `backend/tests/test_architecture.py`.
- Gemini LLM adapter (`backend/app/integrations/llm/`) and `/health`, `/ready` endpoints.

### 1A. Core 3NF Database Schema, Pydantic Validation & Alembic Migration

- Created 4 feature modules under `backend/app/modules/` (`catalog`, `incidents`, `remediation`, `ops`) with **17 strictly 3NF tables** and Pydantic v2 validation schemas:
  - `catalog`: `services`, `mesh_objects`, `slo_configs`, `slo_burn_tiers`, `change_events`
  - `incidents`: `incidents`, `incident_attributions`, `attribution_evidence`, `incident_blast_radius`
  - `remediation`: `remediation_plans`, `remediation_actions`, `idempotency_keys`
  - `ops`: `history_events`, `outbox_events`, `agent_trajectories`, `operator_corrections`, `system_controls`
- Registered all models in `backend/app/db/all_models.py` and applied Alembic migration `d52456ca0954_initial_3nf_core_schema.py` against Postgres.

### 1B. Domain State Machine, AuditStore, Seed Data & Foundation APIs

- **Section 9 State Machine** (`backend/app/domain/lifecycle.py`): pure Python, invalid transitions impossible by construction, enforces verified-only closure and required reasons on return/reopen paths.
- **Section 12 Error Handlers** (`backend/app/core/exceptions/errors.py`, `handlers.py`): distinct 409 conflict codes (`APPROVAL_REQUIRED`, `RECENT_HUMAN_CHANGE`, `INVALID_STATE_TRANSITION`, `CLOSURE_REQUIRES_VERIFICATION`) and normalized 422 validation shape.
- **Postgres `AuditStore` Adapter** (`backend/app/modules/ops/audit_store.py`): append-only `history_events` persistence + chronological reader.
- **Idempotent Kolapata Pay Seed Script** (`backend/scripts/seed_catalog.py`): seeds all 8 Section 3 services, 8 control-plane mesh objects, 5 edge-path SLO configs with 4 burn tiers (`14.4×`, `6×`, `3×`, `1×`), and `global_kill_switch`.
- **Foundation API Endpoints** (`backend/app/api/v1/router.py`): `GET /api/v1/services`, `GET /api/v1/slo`, `PATCH /api/v1/slo/{service_id}`, `GET /api/v1/revisions`, `GET /api/v1/history/{entity_id}`, `GET/PUT /api/v1/controls/kill-switch`.

### 2. R1 & R8: Observe (SLI, Exclusions & Multi-Window Burn Rate) + Fixture Adapters

- **Telemetry Fixture Adapters + Anti-Corruption Layer** (`backend/app/integrations/telemetry/fixture.py`): implements `MetricsQuery`, `LogQuery`, `TraceQuery`, `ChangeEvent` for compact columnar and verbose fixtures, UTC normalization, and OTel/Envoy label/attribute normalization.
- **Pure-Domain SLI & Strategy/Specification Exclusions** (`backend/app/domain/observe.py`): configurable canary, mesh rate-limit (`429`/`RL`), and retry exclusions over both `request_observations` and `metric_series` with per-rule explanations, counterfactual SLIs, canary/shed rates, retry/load amplification, latency p99 per-route SLI, per-merchant SLI, and low-traffic guard.
- **4-Tier Multi-Window Burn Rate Engine** (`backend/app/domain/burn_rate.py`): `14.4×`/`6×`/`3×`/`1×` ANDed windows + single-window comparison, `observed_only` vs `clean_prior` (Errata #5), 72h 1-min counters, counter resets, scrape-gap no-data alert, Occurrences vs Timeslices, OpenSLO v1 & Prometheus rule export.
- **Observe API Endpoints** (`backend/app/modules/observe/`): `GET /api/v1/observations`, `POST /api/v1/scenarios/{scenario_id}/evaluate`, `GET /api/v1/slo/{service_id}/export` wired to live Postgres `SloConfig`.

---

## Next Target

### Step 3 — R2, R3, R9, R10: Correlate, Attribute & Blast Radius

1. Evidence joins (`trace_id`, `x-request-id`, exemplars, normalized labels) with explicit gap reporting and orphan `CLIENT` span handling.
2. `response_flags × reporter` failure-mode classification (`UO`, `UH`, `UT`, `UC`, `RL`, `URX`, genuine upstream 503).
3. Multi-source change ingestion (Git, GitOps, K8s audit, feature flags), mechanism-based candidate ranking, abstention (`NEEDS_REVIEW`), blast radius & severity.
4. Verify against **Scenarios A, D, E, I, J, K, L, O, P**.

---

## Upcoming Roadmap

- **Step 4 (R15 & R16):** Bounded Agent Loop & Code Guardrails — Allowlisted tools, trajectory replay, `L0`–`L3` + kill switch, prompt-injection/output/budget guardrails, LLM + Rules + Fault adapters. _(Scenarios Q, R)_
- **Step 5 (R4, R5, R6, R11, R12):** Safety Chain (Chain of Responsibility), GitOps Saga + Outbox, Separate `cause_removed` vs `symptom_resolved`, human closure. _(Scenarios F, G, H, M)_
- **Step 6 (R14):** Learn — Calibration metrics, PIR generator, operator correction reuse.
- **Step 7 (R7, R13, R17):** Live OTel Collector + Prometheus/Loki/Tempo + Live port swap, Platform self-observability + 3 alerts, HA API (2+ instances behind local LB) + separate worker.
- **Step 8:** Next.js Operator Console, Chaos/Contract Tests, 5 ADRs + C4 diagram.
