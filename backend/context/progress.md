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

### 4. R15 & R16: Bounded Agent Loop & Code Guardrails

- **Pure-Domain Guardrails & Bounded Agent Loop** (`backend/app/domain/agent.py`): allowlisted tool registry (`read` / `suggest` / `mutate`), `AutonomyLevel` (`L0`–`L3`) + `global_kill_switch` enforcement, prompt-injection scanner over untrusted telemetry (`flag_injection` + mutation lockout), output-schema & evidence-grounding validator (`reject_output`), and hard step/token/duration budgets (`budget_breach`).
- **Swappable Reasoning Adapters** (`backend/app/integrations/reasoning/adapters.py`): `RulesReasoningAdapter`, `FaultReasoningAdapter` (`timeout`, `malformed_json`, `hallucinated_ref`, `budget_exceeded`, `unauthorized_tool`), and `GeminiReasoningAdapter`, selected by `REASONING_ADAPTER` config.
- **Agent Orchestration & Trajectory Replay API** (`backend/app/modules/incidents/agent_service.py`, `router.py`): `POST /api/v1/incidents/{id}/agent/run` and `GET /api/v1/incidents/{id}/trajectory` persisting every step into `agent_trajectories` and logging to `AuditStore`.
- **Fixtures & Verification**: generated `fixtures/agentic/scenario-Q.compact.json` and `scenario-R.compact.json`, verified with 67/67 pytest tests, 0 mypy issues (69 files), and 0 ruff issues.

### 5. R4, R5, R6, R11, R12: Recovery Ladder, Safety Chain, GitOps Saga & Verification

- **Pure-Domain Recovery Ladder, Safety Chain & Verification** (`backend/app/domain/remediation.py`): lowest-blast-radius recovery ladder (`propose_recovery_plan`), 6-guard Chain of Responsibility (`KillSwitchGuard`, `EmergencyChangeFreezeGuard`, `SelfHealConflictGuard`, `RecentHumanChangeGuard`, `ApprovalGuard`, `IrreversibleActionGuard`), and separate `cause_removed` vs `symptom_resolved` verification (`evaluate_recovery_verification`).
- **Remediation Service, GitOps Saga + Outbox & REST API** (`backend/app/modules/remediation/service.py`, `router.py`): `POST/GET /api/v1/incidents/{id}/plans`, `POST /api/v1/incidents/{id}/approvals`, `POST /api/v1/incidents/{id}/actions` (with `200` + `action_replayed` idempotent replay, transactional `OutboxEvent`, and saga compensation), `POST /api/v1/incidents/{id}/verification`, and human-only `POST /api/v1/incidents/{id}/closure` (`403` for bots, `409 CLOSURE_REQUIRES_VERIFICATION` if unverified).
- **Fixtures & Verification**: generated Scenarios **F, G, H, M** (all 18 Scenarios A–R now in `fixtures/`), verified with 75/75 pytest tests, 0 mypy issues (73 files), and 0 ruff issues.

### 6. R14: Learn — Calibration Metrics, PIR Generator & Operator Correction Reuse

- **Pure-Domain Learn Engine** (`backend/app/domain/learn.py`): `compute_calibration_metrics` (attribution precision, abstention rate, guardrail block counts), `match_operator_correction_hints` (ranks reusable prior corrections by service, failure mode, and target), and `build_pir_document` + `render_pir_markdown` (blameless PIR with timeline and follow-up actions).
- **Learn Service & REST API** (`backend/app/modules/learn/service.py`, `router.py`): `GET /api/v1/learn/calibration`, `GET /api/v1/learn/hints`, and `GET /api/v1/incidents/{incident_id}/pir?format=json|markdown`.
- **Verification**: 79/79 pytest tests passing, 0 mypy issues (79 files), 0 ruff issues.

### 7. R7, R13, R17: Live Observability Stack, Platform Self-Observability & HA API

- **Live Telemetry Port Swap (`TELEMETRY_ADAPTER=live`)** (`backend/app/integrations/telemetry/live.py`): `LiveTelemetryAdapter` querying Prometheus, Loki, and Tempo through the shared ACL (`normalize_metric_labels`, `normalize_span_attributes`, `to_utc`) + `build_telemetry_adapter()` config selector.
- **Platform Self-Observability & 3 Self-Alerts** (`backend/app/core/observability.py`, `GET /metrics`, `GET /api/v1/ops/self-alerts`, `X-Instance-ID` middleware): Prometheus exposition + live evaluation of `ChaBaganApiErrorRateHigh`, `ChaBaganOutboxBacklogOrFailures`, and `ChaBaganGuardrailSpike`.
- **Live Observability Stack & HA Compose Overlay** (`infra/observability/`, `docker-compose.ha.yml`): OTel Collector, Prometheus + alert rules, Loki, Tempo, and 2-replica FastAPI (`api-1`, `api-2`) behind Nginx round-robin LB (`:8080`) alongside dedicated `cha-bagan-ops-worker`.
- **Verification**: 83/83 pytest tests passing, 0 mypy issues (82 files), 0 ruff issues, `docker-compose.ha.yml` validated.

### 8. Next.js Operator Console, Chaos/Contract Tests, 5 ADRs & C4 Diagram

- **UX-First Next.js 16 Operator Console** (`frontend/src/`): persistent top command bar (4 demo roles, live `X-Instance-ID`, platform self-alert pill, live `global_kill_switch`), 4-tab workspace (`Incident Workbench` with 18-scenario A–R launcher, guided lifecycle stepper, attribution confirm/correct/decline, bounded agent + trajectory replay, recovery ladder + plan-edit approval + idempotent replay + saga failure simulation, separate verification + human-only closure + PIR Markdown export; `Observe & SLO Config` with live `PATCH /slo` recompute; `Learn & Calibration`; `Platform Health & Outbox`), all timestamps displayed in BST (UTC+6).
- **Chaos & Port Contract Tests** (`backend/tests/test_chaos_and_contracts.py`): verifies telemetry port parity (`Fixture` vs `Live`) and mid-incident LLM + worker outage resilience with zero lost or duplicated actions.
- **Architecture Documentation** (`docs/adrs/ADR-001`..`ADR-005` + `docs/architecture-c4.md`): 5 ADRs (including GitOps self-heal conflict prevention and code guardrails outside the LLM) and C4 Context & Container diagrams.
- **Verification**: Backend **88/88 pytest**, **0 mypy** (83 files), **0 ruff**; Frontend **0 ESLint**, **production Next.js build passing**; full 10-container HA + live OTel/Prometheus/Loki/Tempo stack verified live.

---

## Status: ALL STEPS (0–8) COMPLETE (R1–R17, Scenarios A–R)
