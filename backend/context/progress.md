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

### 3. R2, R3, R9, R10: Correlate, Attribute & Blast Radius

- **Pure-Domain Telemetry Correlation & Failure Classifier** (`backend/app/domain/correlate.py`): joins metrics (including exemplars), logs, and traces across `trace_id`, `x-request-id`, and normalized service labels; detects orphan `CLIENT` spans; classifies `response_flags × reporter` (`UO`, `UH`, `UT`, `UC`, `RL`, `URX`, genuine upstream `503`, latency degradation); and reports explicit telemetry/join gaps.
- **Pure-Domain Attribution, Abstention & Blast Radius Engine** (`backend/app/domain/attribute.py`): mechanism-based candidate ranking across multi-source changes (`git`, `gitops`, `k8s_audit`, `feature_flag`), exact target alignment blocking near-identical name decoys (`fx-rates-cache` vs `fx-rates-service`), abstention (`NEEDS_REVIEW`) when evidence is missing/ambiguous/non-causal, per-(service, route, pod, merchant) blast radius, and calibrated severity (`SEV-1`/`SEV-2`/`SEV-3`/`UNATTRIBUTED`).
- **Incidents Service & REST API** (`backend/app/modules/incidents/service.py`, `router.py`): `POST /api/v1/incidents/analyze`, `GET /api/v1/incidents`, `GET /api/v1/incidents/{id}`, `PATCH /api/v1/incidents/{id}` persisting 3NF incident/attribution/evidence/blast-radius/change rows and append-only `AuditStore` lifecycle transitions.
- **Fixtures & Verification**: generated compact fixtures and verified **Scenarios A, D, E, I, J, K, L, O, P** (50/50 pytest tests passing + live Postgres smoke test).

---

## Next Target

### Step 4 — R15 & R16: Bounded Agent Loop & Code Guardrails

1. Allowlisted tool registry + bounded agent loop with trajectory persistence & replay (`GET /api/v1/incidents/{id}/trajectory`).
2. Autonomy levels (`L0`–`L3`) + live `global_kill_switch` enforcement.
3. Prompt-injection, output-schema, and token/step budget guardrails + swappable LLM / Rules / Fault reasoning adapters.
4. Verify against **Scenarios Q, R**.

---

## Upcoming Roadmap

- **Step 5 (R4, R5, R6, R11, R12):** Safety Chain (Chain of Responsibility), GitOps Saga + Outbox, Separate `cause_removed` vs `symptom_resolved`, human closure. _(Scenarios F, G, H, M)_
- **Step 6 (R14):** Learn — Calibration metrics, PIR generator, operator correction reuse.
- **Step 7 (R7, R13, R17):** Live OTel Collector + Prometheus/Loki/Tempo + Live port swap, Platform self-observability + 3 alerts, HA API (2+ instances behind local LB) + separate worker.
- **Step 8:** Next.js Operator Console, Chaos/Contract Tests, 5 ADRs + C4 diagram.
