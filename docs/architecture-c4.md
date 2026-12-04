# CHA-BAGAN OPS AI — System Architecture

> **Architectural Style:** Hexagonal Architecture (Ports & Adapters) inside a Modular Monolith, deployed as a Stateless High-Availability (HA) API tier behind Nginx with a PostgreSQL-backed Transactional Outbox Worker and OpenTelemetry Observability Stack.

---

## 1. Architectural Principles & Trust Boundaries

| Principle | Implementation in CHA-BAGAN OPS AI | ADR |
| :--- | :--- | :--- |
| **Pure Domain Core** | `backend/app/domain/` has zero imports of FastAPI, SQLAlchemy, HTTP clients, or LLM SDKs. All SLI math, correlation, attribution, guardrails, recovery ladder, and calibration run deterministically in pure Python. | [ADR-001](adrs/ADR-001-hexagonal-architecture.md) |
| **GitOps-Safe Remediation** | Direct cluster patching is refused when Argo CD `selfHeal` is active; remediation emits GitOps revert PRs via Transactional Outbox + Saga compensation. | [ADR-002](adrs/ADR-002-gitops-self-heal-safety.md) |
| **Code Enforces Safety, Never Prompts** | 5-layer code guardrails wrap the LLM outside the prompt (injection sanitization, tool allowlist, grounding/schema check, step/token/time/repeat budgets, circuit-breaker fallback). | [ADR-003](adrs/ADR-003-code-guardrails-outside-model.md) |
| **User-Visible SLI First** | Edge SLI excludes canary traffic, mesh-rejected `429` shedding, and internal retries; evaluated with Google SRE 4-tier multi-window burn rates. | [ADR-004](adrs/ADR-004-sli-exclusions-and-burn-rate.md) |
| **Stateless HA + Atomic Side Effects** | Two stateless API replicas (`api-1`, `api-2`) share PostgreSQL 17; side effects are written atomically to `outbox_event` and dispatched by a separate worker using `FOR UPDATE SKIP LOCKED`. | [ADR-005](adrs/ADR-005-transactional-outbox-and-ha.md) |

---

## 2. C4 Level 1 — System Context

```mermaid
flowchart LR
  subgraph Personas["Human Operators (4 RBAC Demo Profiles)"]
    SRE["SRE On-Call<br/>Triage, Agent, Approve, Verify, Close"]
    PE["Platform Engineer<br/>Mesh Diffs, GitOps Self-Heal, Outbox"]
    SO["Service Owner<br/>Evidence Audit, Confirm/Correct Attribution"]
    EM["Engineering Manager<br/>30d Error Budget, Calibration, PIR"]
  end

  SYS["CHA-BAGAN OPS AI<br/>Agentic Incident Commander<br/>(Next.js Console + HA FastAPI + Outbox Worker)"]

  subgraph Mesh["Kolapata Pay Service Mesh (8 Services, 8 Mesh Objects)"]
    EDGE["Edge Path: gateway-edge -> payments-api -> ledger / kyc / fx-rates"]
    OFF["Off-Edge: settlement-service, notification-service, fx-rates-cache"]
  end

  OBS["Observability Stack<br/>OTel Collector -> Prometheus, Loki, Tempo<br/>(or Deterministic Fixtures A-R)"]
  GIT["Change & GitOps Plane<br/>Git Commits, Argo CD Sync/Self-Heal,<br/>K8s Audit, Feature Flags"]
  LLM["External LLM Provider<br/>Gemini API<br/>(Circuit Breaker -> Rules Fallback)"]

  Personas -->|"HTTPS / Browser UI (:3000)"| SYS
  Mesh -->|"OTLP Traces, Logs, Metrics"| OBS
  SYS -->|"PromQL / LogQL / TraceQL<br/>(Read-Only Telemetry Port)"| OBS
  SYS -->|"Read Change History +<br/>Emit GitOps Revert PR Webhook"| GIT
  SYS -->|"Bounded Structured Prompts<br/>(5 Code Guardrails)"| LLM
```

---

## 3. C4 Level 2 — Container & Deployment Topology (10 Docker Containers)

```mermaid
flowchart TD
  Browser["Operator Browser"] -->|"HTTP :3000"| Web["cha-bagan-ops-web<br/>Next.js 16 + React 19 + Tailwind<br/>(4 Tabs, Role Switcher, BST Clock)"]

  Web -->|"REST + CORS :8080"| LB["cha-bagan-ops-lb<br/>Nginx Round-Robin + Passive Failover<br/>(X-Instance-ID preserved)"]

  LB -->|"HTTP :8000"| API1["cha-bagan-ops-api (api-1)<br/>FastAPI + Uvicorn (Stateless)"]
  LB -->|"HTTP :8000"| API2["cha-bagan-ops-api-2 (api-2)<br/>FastAPI + Uvicorn (Stateless)"]

  API1 -->|"SQLAlchemy Async :5432"| DB[("cha-bagan-ops-db<br/>PostgreSQL 17 + pgvector<br/>17 3NF Tables + Outbox + AuditStore")]
  API2 -->|"SQLAlchemy Async :5432"| DB

  Worker["cha-bagan-ops-worker<br/>Outbox Poller (FOR UPDATE SKIP LOCKED)<br/>Bounded Retries + Dead-Letter"] -->|"Poll & Mark Dispatched"| DB
  Worker -->|"Optional HTTP Webhook<br/>(GitOps PR / Pager / Slack)"| Ext["External Webhook Receiver"]

  API1 -.->|"Circuit-Breaker Protected HTTPS"| Gemini["Gemini API (Optional)"]
  API2 -.->|"Circuit-Breaker Protected HTTPS"| Gemini

  subgraph ObsStack["Observability & Self-Monitoring Stack"]
    OTel["cha-bagan-ops-otel<br/>OTel Collector (:4317 gRPC / :4318 HTTP)"]
    Prom["cha-bagan-ops-prometheus (:9090)<br/>15s Scrape + 3 Platform Self-Alerts"]
    Loki["cha-bagan-ops-loki (:3100)<br/>Structured Log Store"]
    Tempo["cha-bagan-ops-tempo (:3200)<br/>Distributed Trace Store"]
  end

  OTel -->|"Prometheus Exporter :8889"| Prom
  OTel -->|"OTLP HTTP"| Loki
  OTel -->|"OTLP gRPC"| Tempo

  Prom -->|"Scrape GET /metrics (15s)"| API1
  Prom -->|"Scrape GET /metrics (15s)"| API2

  API1 -->|"Live Mode: PromQL / LogQL / TraceQL"| Prom
  API1 -->|"Live Mode: LogQL"| Loki
  API1 -->|"Live Mode: Trace Search"| Tempo
```

---

## 4. C4 Level 3 — Backend Hexagonal Component Architecture

```mermaid
flowchart LR
  subgraph Driving["Driving Adapters (HTTP / CLI / Worker)"]
    R_OBS["observe/router.py<br/>GET /observations, /slo, PATCH /slo, /export"]
    R_INC["incidents/router.py<br/>POST /analyze, /attribution, /agent/run, /trajectory"]
    R_REM["remediation/router.py<br/>POST /plans, /approvals, /actions, /verification, /closure"]
    R_LRN["learn/router.py<br/>GET /learn/calibration, /hints, /pir"]
    R_OPS["ops/router.py<br/>GET /services, /self-alerts, /outbox, PUT /kill-switch, /metrics"]
    W_LOOP["worker.py<br/>Background Outbox Dispatcher"]
  end

  subgraph App["Application Services (Transactions, Orchestration, Audit)"]
    S_INC["incidents/service.py & agent_service.py"]
    S_REM["remediation/service.py (Saga + Idempotency + Outbox)"]
    S_LRN["learn/service.py (PIR + Calibration + Hints)"]
    AUDIT["core/audit.py (Append-Only AuditStore)"]
  end

  subgraph Domain["Pure Domain Core (backend/app/domain/ — Zero External Deps)"]
    D_OBS["observe.py<br/>Dual-Path SLI, Counterfactual Exclusions,<br/>4-Tier Multi-Window Burn Rate"]
    D_COR["correlate.py & attribute.py<br/>Timeline Correlation, Mesh Object/Field Diff,<br/>Blast Radius, Retry Amplification"]
    D_AGT["agent.py<br/>Bounded Loop + 5-Layer Code Guardrails"]
    D_REM["remediation.py<br/>5-Step Recovery Ladder + 6-Guard Safety Chain"]
    D_LIF["lifecycle.py<br/>Strict State Machine<br/>SUSPECTED->ATTRIBUTED->MITIGATING->VERIFIED->RESOLVED"]
    D_LRN["learn.py<br/>Calibration Metrics + Prior-Correction Hints"]
  end

  subgraph Ports["Driven Ports & Swappable Adapters"]
    P_TEL["TelemetryPort<br/>FixtureAdapter (A-R) | LiveAdapter (Prom/Loki/Tempo)"]
    P_RSN["ReasoningPort<br/>CircuitBreaker(GeminiAdapter -> RulesAdapter) | FaultAdapter"]
    P_DB["PostgresRepository<br/>17 3NF Models + Alembic Migrations"]
  end

  Driving --> App
  App --> Domain
  App --> AUDIT
  App --> Ports
```

---

## 5. End-to-End Incident Lifecycle & Safety Sequence

```mermaid
sequenceDiagram
  autonumber
  actor Human as Operator (SRE / Owner)
  participant UI as Next.js Console
  participant API as FastAPI (api-1 / api-2)
  participant Guard as 5-Layer Agent & 6-Guard Safety
  participant LLM as Gemini / Rules Fallback
  participant DB as PostgreSQL (3NF + Outbox)
  participant Worker as Outbox Worker

  Human->>UI: Launch Scenario (A-R) + Autonomy (L0-L3)
  UI->>API: POST /api/v1/incidents/analyze
  API->>DB: Load SLO, Mesh Topology & Prior Correction Hints
  API->>API: Observe (SLI + Exclusions + 4-Tier Burn Rate) -> Correlate -> Attribute
  API->>DB: Persist Incident (ATTRIBUTED) + Attributions + Blast Radius + Audit
  API-->>UI: Incident + Evidence Badges + Uncertainty Band

  Human->>UI: Confirm / Correct / Decline Attribution
  UI->>API: POST /api/v1/incidents/{id}/attribution
  API->>DB: Save OperatorCorrection (feeds Learn calibration & future hints)

  Human->>UI: Run Bounded Agent (rules / gemini / fault)
  UI->>API: POST /api/v1/incidents/{id}/agent/run
  API->>Guard: Sanitize telemetry (Layer 1) + Enforce allowlist (Layer 2)
  Guard->>LLM: Structured reasoning call (Layer 5 Circuit Breaker)
  LLM-->>Guard: Proposed step / evidence refs
  Guard->>Guard: Verify schema & grounding (Layer 3) + step/token/time/repeat budget (Layer 4)
  API->>DB: Persist AgentTrajectoryStep rows
  API-->>UI: Completed result or Guardrail Halt reason

  Human->>UI: Propose Plan -> Approve/Edit -> Execute Action (with Idempotency Key)
  UI->>API: POST /plans -> POST /approvals -> POST /actions
  API->>Guard: Check 6-Guard Chain (KillSwitch, Autonomy, GitOps Self-Heal, Approval, Idempotency, Saga)
  API->>DB: Atomic TX: Execution State + OutboxEvent + AuditLog
  API-->>UI: 201 Executed (or 200 Idempotent Replay on duplicate key)

  Worker->>DB: Poll outbox_event (FOR UPDATE SKIP LOCKED)
  Worker->>Worker: Dispatch GitOps PR / Webhook (bounded retries)
  Worker->>DB: Mark DISPATCHED (or DEAD_LETTER on exhausted retries)

  Human->>UI: Record Separate Verification (cause_removed + symptom_resolved)
  UI->>API: POST /api/v1/incidents/{id}/verification
  Human->>UI: Close Incident (Human Only — Bot gets 403)
  UI->>API: POST /api/v1/incidents/{id}/closure
  API->>DB: Transition VERIFIED -> RESOLVED + Error Budget Consumed
  Human->>UI: Export PIR (Markdown / JSON)
  UI->>API: GET /api/v1/incidents/{id}/pir?format=markdown
```

---

## 6. Data Architecture (17 Normalized 3NF PostgreSQL Tables)

| Domain Group | Tables | Purpose |
| :--- | :--- | :--- |
| **Topology & SLOs** | `service`, `mesh_object`, `slo_config`, `change_event` | Kolapata Pay 8 services, 8 Istio/Envoy objects, edge SLO targets/exclusions, Git/ArgoCD/K8s/Flag change history. |
| **Incidents & Attribution** | `incident`, `incident_attribution`, `attribution_evidence`, `blast_radius_slice` | Incident lifecycle state, ranked root-cause hypotheses with object/field diffs, grounded evidence pointers, affected routes/pods/merchants. |
| **Agent Observability** | `agent_trajectory_step` | Every agent reasoning step, tool call, guardrail decision, latency (`duration_ms`), and token count. |
| **Remediation & Saga** | `remediation_plan`, `remediation_action`, `idempotency_record`, `outbox_event` | 5-step ladder plans, approval metadata, idempotency replay keys, and transactional outbox queue (`PENDING`/`DISPATCHED`/`DEAD_LETTER`). |
| **Governance & Learning** | `audit_event`, `safety_control`, `operator_correction`, `post_incident_review` | Append-only audit trail, `global_kill_switch`, human confirm/correct/decline ledger for calibration & hints, and generated PIRs. |

---

## 7. High-Availability, Resilience & Failure-Mode Matrix

| Failure Mode | How the Architecture Handles It | Verification |
| :--- | :--- | :--- |
| **API Replica Crash (`api-1` down)** | Nginx LB passively fails over to `api-2`; zero session state lives in API memory (all state in PostgreSQL). | `docker-compose.ha.yml` + HA round-robin check |
| **LLM Outage / Timeout / Rate Limit** | `CircuitBreakerReasoningAdapter` trips after consecutive failures and transparently falls back to deterministic `RulesReasoningAdapter`. | `test_chaos_and_contracts.py` |
| **Prompt Injection / Hallucinated Ref / Infinite Loop** | 5-layer code guardrails sanitize input, verify every evidence ref against real DB/telemetry IDs, reject invented probabilities, and halt on budget/repeat-plan violation. | Scenarios Q & R + `test_agent.py` |
| **Argo CD Self-Heal Active (Controller Fight)** | Safety Chain Guard #3 refuses direct cluster patch (`is_direct_patch=true`) and enforces GitOps revert PR via Outbox. | Scenario G + `test_remediation.py` |
| **Duplicate Execute Click / Network Retry** | `idempotency_record` enforces unique `(incident_id, idempotency_key)` and returns `200` idempotent replay without duplicating side effects or outbox rows. | `test_remediation.py` + live E2E |
| **Outbox Worker Down During Remediation** | API transaction still commits `outbox_event` (`PENDING`); when worker recovers, `SKIP LOCKED` poller drains backlog with zero data loss; Prometheus Self-Alert fires if events stay stuck. | `test_chaos_and_contracts.py` + `prometheus-alerts.yml` |
| **Bot Attempts Incident Closure** | Closure endpoint enforces human-only actor boundary and returns `403 FORBIDDEN` for non-human/bot actors. | `test_remediation.py` + UI 403 test button |

---

## 8. Architecture Decision Records (ADRs)

- [ADR-001: Hexagonal Architecture & Pure Domain Core](adrs/ADR-001-hexagonal-architecture.md)
- [ADR-002: GitOps-Safe Remediation & Self-Heal Guard](adrs/ADR-002-gitops-self-heal-safety.md)
- [ADR-003: 5-Layer Code Guardrails Outside the Model](adrs/ADR-003-code-guardrails-outside-model.md)
- [ADR-004: User-Visible SLI Exclusions & Multi-Window Burn Rate](adrs/ADR-004-sli-exclusions-and-burn-rate.md)
- [ADR-005: Transactional Outbox, Idempotency & Stateless HA](adrs/ADR-005-transactional-outbox-and-ha.md)
