# CHA-BAGAN OPS AI — API Documentation

- **Base URL (local):** `http://localhost:8000`
- **API Prefix:** `/api/v1` (except health probes at root)
- **Interactive Swagger UI:** `http://localhost:8000/docs`
- **Timestamps:** Stored in UTC, returned in ISO 8601 (`Z` / explicit offset); display in Bangladesh Standard Time (`UTC+6`) in UI.

---

## Standard Error Format & Validation Order (Section 12)

All application, lifecycle, and validation errors return the same JSON envelope:

```json
{
  "error": "<CODE>",
  "message": "<human-readable summary>",
  "detail": "<what the caller can act on>"
}
```

Validation runs strictly in this order:
1. **Field presence & type** → `422` (`VALIDATION_ERROR`)
2. **Identifier resolution** → `404` (`NOT_FOUND` — unknown IDs are never silently substituted)
3. **Idempotency check** → `200` (returns original outcome + records `action_replayed`; checked *before* state so retries never turn into `409`)
4. **Authorisation & Approval** → `403` (`FORBIDDEN`) or `409` (`APPROVAL_REQUIRED`)
5. **State preconditions & safety guards** → `409` (`INVALID_STATE_TRANSITION`, `CLOSURE_REQUIRES_VERIFICATION`, `RECENT_HUMAN_CHANGE`)
6. **Dependency failure** → `503` (`AI_UNAVAILABLE` — input preserved for manual review)

---

## Implemented Endpoints

### 1. Health & Readiness

#### `GET /health`
Process liveness check (no database dependency).

- **Response `200 OK`:**
```json
{
  "status": "ok",
  "app_name": "CHA-BAGAN OPS AI"
}
```

#### `GET /ready` *(alias: `GET /health/db`)*
Dependency readiness check — verifies PostgreSQL connection and `pgvector` extension.

- **Response `200 OK`:**
```json
{
  "status": "ready",
  "database": "connected",
  "version": "PostgreSQL 17.11 ...",
  "has_vector": "yes"
}
```

---

### 2. Catalog & SLO Configuration

#### `GET /api/v1/services`
Returns the Kolapata Pay service directory, owning teams, and edge request-path membership (Section 3, R1).

- **Response `200 OK`:**
```json
[
  {
    "id": "payments-api",
    "display_name": "Payments API",
    "owning_team": "TEAM-PAYMENTS",
    "is_edge_path": true,
    "notes": "Customer-facing API; returns 503s when a dependency misbehaves."
  }
]
```

#### `GET /api/v1/slo`
Returns every configured service's SLO objective, budget window, exclusion flags, budgeting method, and 4-tier burn-rate ladder (R1, R8).

- **Response `200 OK`:**
```json
[
  {
    "id": "uuid",
    "service_id": "payments-api",
    "objective": "0.99900",
    "window_days": 30,
    "latency_p99_threshold_ms": 500,
    "exclude_canary": true,
    "exclude_mesh_rejected": true,
    "exclude_retries": true,
    "budgeting_method": "occurrences",
    "low_traffic_min_requests": 100,
    "updated_at": "2026-12-04T10:11:03Z",
    "burn_tiers": [
      { "tier": 1, "long_window_minutes": 60, "short_window_minutes": 5, "burn_rate_threshold": "14.40" },
      { "tier": 2, "long_window_minutes": 360, "short_window_minutes": 30, "burn_rate_threshold": "6.00" },
      { "tier": 3, "long_window_minutes": 1440, "short_window_minutes": 120, "burn_rate_threshold": "3.00" },
      { "tier": 4, "long_window_minutes": 4320, "short_window_minutes": 360, "burn_rate_threshold": "1.00" }
    ]
  }
]
```

#### `PATCH /api/v1/slo/{service_id}`
Updates a service's SLO objective, window, exclusion rules, or burn tiers live in Postgres **without code changes or telemetry re-ingestion** (R1 requirement).

- **Path Parameter:** `service_id` (e.g. `payments-api`)
- **Request Body (all fields optional):**
```json
{
  "objective": "0.99000",
  "exclude_canary": true,
  "exclude_mesh_rejected": true,
  "exclude_retries": true,
  "budgeting_method": "occurrences"
}
```
- **Validation Rules:**
  - `0 < objective < 1`
  - `window_days > 0`
  - For each tier in `burn_tiers`: `1 <= tier <= 4`, `long_window_minutes > short_window_minutes`, `burn_rate_threshold > 0`
- **Response `200 OK`:** Updated `SloConfigRead` object.
- **Errors:** `404 NOT_FOUND` if `service_id` has no SLO config; `422 VALIDATION_ERROR` on invalid values.

#### `GET /api/v1/revisions`
Lists ingested configuration/change events across all 4 sources (`git`, `gitops`, `k8s_audit`, `feature_flag`), ordered newest first (R2, R10).

- **Query Parameters (optional):**
  - `mesh_object_id` — filter by control-plane object (e.g. `DestinationRule/ledger-service`)
  - `source_type` — `git` | `gitops` | `k8s_audit` | `feature_flag`
- **Response `200 OK`:**
```json
[
  {
    "id": "CFG-014",
    "source_type": "git",
    "mesh_object_id": "DestinationRule/ledger-service",
    "raw_target_ref": null,
    "field": "trafficPolicy.connectionPool.tcp.maxConnections",
    "previous_value": "200",
    "current_value": "20",
    "commit_sha": "a41f9c2",
    "author": "farhana.akter@kolapata.example",
    "actor_type": "human",
    "committed_at": "2026-12-03T02:01:00+06:00",
    "merged_at": null,
    "synced_at": null,
    "message": "hotfix: cap ledger upstream connections during freeze",
    "is_emergency": false,
    "emergency_change_record_id": null
  }
]
```

---

### 3. Ops, Audit History & Guardrail Controls

#### `GET /api/v1/history/{entity_id}`
Returns the immutable, append-only decision history for an incident (`INC-*`), plan (`PLAN-*`), or action (`ACT-*`), ordered chronologically (Section 9, 11).

- **Path Parameter:** `entity_id` (e.g. `INC-004`)
- **Response `200 OK`:**
```json
[
  {
    "id": "uuid",
    "entity_type": "incident",
    "entity_id": "INC-004",
    "event_type": "cause_attributed",
    "actor": "sre-demo",
    "actor_role": "sre",
    "note": "Attributed to DestinationRule/ledger-service maxConnections 200 -> 20",
    "payload": { "commit_sha": "a41f9c2" },
    "occurred_at": "2026-12-03T02:05:12Z"
  }
]
```

#### `GET /api/v1/controls/kill-switch`
Returns the current global agent kill-switch state (R15). When enabled, all incidents drop to autonomy level `L0` (observe-only) within one step.

- **Response `200 OK`:**
```json
{
  "key": "global_kill_switch",
  "is_enabled": false,
  "updated_by": "system-seed",
  "reason": "Initial default state (kill switch off).",
  "updated_at": "2026-12-04T10:11:03Z"
}
```

#### `PUT /api/v1/controls/kill-switch`
Enables or disables the global kill switch (R15).

- **Request Body:**
```json
{
  "is_enabled": true,
  "updated_by": "sre-oncall",
  "reason": "Halting autonomous actions during emergency freeze"
}
```
- **Response `200 OK`:** Updated `SystemControlRead` object.

---

### 4. Observe — SLI, Exclusions, Multi-Window Burn Rate & Rule Export (Step 2 — R1, R8)

#### `GET /api/v1/observations`
Evaluates a fixture scenario against the service's live Postgres `SloConfig`, returning availability SLI over **both** `request_observations` and `metric_series`, per-rule exclusion counts and counterfactual SLIs, latency p99 per-route SLI, per-merchant SLI, and 4-tier multi-window burn rate.

- **Query Parameters:**
  - `scenario_id` *(required)* — e.g. `A`, `B`, `C`, `D`, `N`
  - `service_id` *(optional, default `payments-api`)*
  - `window_assumption` *(optional, default `observed_only`)* — `observed_only` | `clean_prior` (Errata #5)
  - `prefer_corrected` *(optional, default `false`)* — prefer `fixtures/corrected/` when present
  - `include_raw` *(optional, default `false`)* — include capped raw telemetry samples
  - `limit` *(optional, default `50`, `0..500`)* — max raw items per signal when `include_raw=true`
- **Response `200 OK`:** JSON containing `slo_applied`, `sli_from_requests`, `sli_from_metrics`, `latency_sli`, `per_merchant_sli`, `burn_rate`, `telemetry_counts` (and `raw` when requested).
- **Errors:** `404 NOT_FOUND` if `service_id` has no SLO config or `scenario_id` fixture is not found (never silently substituted).

#### `POST /api/v1/scenarios/{scenario_id}/evaluate`
Replays either a file-backed scenario from `FIXTURES_DIR` or an inline `fixture` JSON payload through the Observe pipeline using live Postgres `SloConfig`.

- **Path Parameter:** `scenario_id`
- **Request Body (all fields optional):**
```json
{
  "service_id": "payments-api",
  "window_assumption": "observed_only",
  "prefer_corrected": false,
  "include_raw": false,
  "raw_limit": 50,
  "fixture": null
}
```
- **Response `200 OK`:** Same structured Observe evaluation payload as `GET /api/v1/observations`.

#### `GET /api/v1/slo/{service_id}/export`
Exports the service's live Postgres `SloConfig` and 4-tier burn ladder as OpenSLO v1 or Prometheus alerting rules (R8).

- **Path Parameter:** `service_id` (e.g. `payments-api`)
- **Query Parameter:** `format` — `openslo` *(default)* | `prometheus`
- **Response `200 OK`:** OpenSLO v1 spec object or Prometheus `groups` alerting rules object (including the scrape-gap `absent()` alert).

---

### 5. Incidents — Correlate, Attribute & Blast Radius (Step 3 — R2, R3, R9, R10)

#### `POST /api/v1/incidents/analyze`
Runs the full **Observe → Correlate → Attribute → Blast Radius** pipeline for a scenario fixture against live Postgres `Service`, `SloConfig`, and `MeshObject` catalog rows, persists the `Incident`, ranked `IncidentAttribution` candidates, `AttributionEvidence`, `IncidentBlastRadius`, `ChangeEvent` records, and append-only `AuditStore` lifecycle events.

- **Request Body:**
```json
{
  "scenario_id": "A",
  "service_id": "payments-api",
  "incident_id": null,
  "window_assumption": "observed_only",
  "prefer_corrected": false,
  "actor": "cha-bagan-correlator"
}
```
- **Response `201 Created`:** `{ "incident": IncidentRead, "correlation": ..., "attribution": ..., "prior_correction_hints": [...] }`
- **Errors:** `404 NOT_FOUND` if scenario fixture or service/SLO is missing.

#### `GET /api/v1/incidents`
Lists persisted incidents (with nested `attributions`, `evidence`, and `blast_radius`) ordered newest first.
- **Query Parameters:** `status`, `severity`, `service_id` (all optional).

#### `GET /api/v1/incidents/{incident_id}`
Returns the full `IncidentRead` view for a single incident.

#### `PATCH /api/v1/incidents/{incident_id}`
Updates `status` (enforced by the Section 9 lifecycle state machine), `severity`, `severity_reason`, or `autonomy_level`, recording an append-only `AuditStore` event.
- **Errors:** `409 INVALID_STATE_TRANSITION` or `409 CLOSURE_REQUIRES_VERIFICATION` on illegal transitions.

#### `POST /api/v1/incidents/{incident_id}/attribution`
Allows an operator to `confirm`, `decline` (moves incident to `NEEDS_REVIEW`), or `correct` (inserts rank-1 `corrected` attribution and transitions `NEEDS_REVIEW → ATTRIBUTED`) an incident's attribution. Records an `OperatorCorrection` row on `decline`/`correct` and an append-only `AuditStore` event.

- **Request Body:**
```json
{
  "decision": "confirm",
  "attribution_id": null,
  "mesh_object_id": null,
  "change_event_id": null,
  "field": null,
  "failure_mode": null,
  "actor": "sre@kolapata.example",
  "rationale": "Verified in Envoy config"
}
```
- **Response `200 OK`:** Updated `IncidentRead` object.

---

### 6. Bounded Agent Loop & Trajectory Replay (Step 4 — R15, R16)

#### `POST /api/v1/incidents/{incident_id}/agent/run`
Runs the bounded, code-guardrailed agent loop for a persisted incident using the configured swappable `Reasoning` adapter (`gemini` | `rules` | `fault`), enforcing tool allowlists, `AutonomyLevel` (`L0`–`L3`), live `global_kill_switch`, prompt-injection scanning, output-schema & evidence-grounding validation, and step/token/duration budgets. Persists every step into `agent_trajectories` and appends an `AuditStore` summary event.

- **Request Body (all fields optional):**
```json
{
  "scenario_id": "Q",
  "reasoning_adapter": "rules",
  "fault_mode": "malformed_json",
  "approval_granted": false,
  "max_steps": 6,
  "max_tokens": 8000,
  "max_duration_ms": 15000,
  "actor": "cha-bagan-agent"
}
```
- **Response `200 OK`:** `{ "result": AgentRunResult, "trajectory_steps_recorded": int }`

#### `GET /api/v1/incidents/{incident_id}/trajectory`
Replays all persisted `AgentTrajectory` steps, tool calls, and guardrail decisions (`allow`, `flag_injection`, `reject_output`, `budget_breach`, `policy_deny`) for an incident in chronological `step_number` order.

- **Response `200 OK`:** `list[AgentTrajectoryRead]`

---

### 7. Remediation, Safety Chain, GitOps Saga, Verification & Closure (Step 5 — R4, R5, R6, R11, R12)

#### `POST /api/v1/incidents/{incident_id}/plans`
Proposes a lowest-blast-radius recovery ladder plan (auto-generated via `propose_recovery_plan` or explicit `actions`), tags each action with `IdempotencyClass` and `reversibility_assessment`, and advances the incident lifecycle (`ATTRIBUTED → PLANNING → AWAITING_APPROVAL` / `EXECUTING` / `ESCALATED`).
- **Response `201 Created`:** `RemediationPlanRead`

#### `GET /api/v1/incidents/{incident_id}/plans`
Lists all remediation plans and actions for an incident.

#### `POST /api/v1/incidents/{incident_id}/approvals`
Approves, rejects, or escalates a remediation plan (`AWAITING_APPROVAL → EXECUTING` / `NEEDS_REVIEW` / `ESCALATED`), recording actor, role, and rationale.
- **Response `200 OK`:** Updated `RemediationPlanRead`

#### `POST /api/v1/incidents/{incident_id}/actions`
Executes an action through:
1. **Idempotency cache**: duplicate `idempotency_key` returns **`200 OK`** with `action_replayed: true` and incremented `replay_count` (never re-executes).
2. **Chain of Responsibility Safety Chain**: `KillSwitchGuard`, `EmergencyChangeFreezeGuard`, `SelfHealConflictGuard`, `RecentHumanChangeGuard` (`409 RECENT_HUMAN_CHANGE`), `ApprovalGuard` (`409 APPROVAL_REQUIRED`), `IrreversibleActionGuard`.
3. **GitOps Saga + Outbox**: persists `OutboxEvent` (`gitops.remediation` or `gitops.compensation` on mid-saga failure) in the same transaction and advances `EXECUTING → VERIFYING`.
- **Response `201 Created`** (first execution) or **`200 OK`** (idempotent replay).

#### `POST /api/v1/incidents/{incident_id}/verification`
Records independent `cause_removed` and `symptom_resolved` verification timestamps (enforcing `post_sli >= slo.objective` when supplied).
- **Response `200 OK`:** `{ "incident": IncidentRead, "cause_removed": bool, "symptom_resolved": bool, "fully_verified": bool, "summary": str }`

#### `POST /api/v1/incidents/{incident_id}/closure`
Human-only closure (`403 FORBIDDEN` for bots/service accounts). Refuses with `409 CLOSURE_REQUIRES_VERIFICATION` unless both `cause_removed_at` and `symptom_resolved_at` are recorded.
- **Response `200 OK`:** `IncidentRead` (`status: "RESOLVED"`)

#### `GET /api/v1/ops/outbox` & `POST /api/v1/ops/outbox/dispatch`
Inspects transactional `OutboxEvent` rows and dispatches `pending` events (`SKIP LOCKED`), marking them `dispatched` with `attempts` and `dispatched_at`. Also runnable as a standalone worker (`python -m app.modules.ops.outbox_worker`).

---

### 8. Learn — Calibration, Correction Reuse & PIR Export (Step 6 — R14)

#### `GET /api/v1/learn/calibration`
Computes live calibration metrics across persisted incidents, attributions, agent trajectories, and operator corrections:
- `attribution_precision`, `abstention_rate`, `confirmed`/`corrected`/`declined`/`proposed` counts, `guardrail_blocks` (`flag_injection`, `reject_output`, `budget_breach`, `policy_deny`), and recent `operator_corrections`.

#### `GET /api/v1/learn/hints`
Returns ranked prior `OperatorCorrection` hints matching `service_id`, optional `failure_mode`, and optional `mesh_object_id` so recurring failure modes reuse past operator learnings.

#### `GET /api/v1/incidents/{incident_id}/pir`
Generates a complete Post-Incident Review (PIR) assembled from incident metadata, root cause + evidence count, blast radius, remediation actions, guardrail events, operator corrections, chronological `HistoryEvent` timeline, and follow-up actions.
- **Query Parameter:** `format=json` *(default)* | `format=markdown` (`text/markdown`)

---

### 9. Platform Self-Observability & HA (Step 7 — R7, R13, R17)

#### `GET /metrics`
Prometheus text-format (`0.0.4`) self-observability endpoint exposing `cha_bagan_api_up`, `cha_bagan_http_requests_total`, `cha_bagan_http_errors_total`, `cha_bagan_http_request_duration_seconds_*`, `cha_bagan_outbox_pending_total`, `cha_bagan_outbox_failed_total`, and `cha_bagan_guardrail_blocks_total`. Every response also carries `X-Instance-ID`.

#### `GET /api/v1/ops/self-alerts`
Live evaluation of the 3 platform self-alerts (`ChaBaganApiErrorRateHigh`, `ChaBaganOutboxBacklogOrFailures`, `ChaBaganGuardrailSpike`), mirrored in `infra/observability/prometheus-alerts.yml`.
