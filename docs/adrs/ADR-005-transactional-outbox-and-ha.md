# ADR-005: Transactional Outbox, Idempotency & HA API with Separate Worker

- **Status:** Accepted
- **Context:** Action execution must survive API replica restarts, worker outages, and duplicate retries without losing or double-applying side effects (R5, R11, R17).
- **Decision:**
  - Store `IdempotencyKey` and `OutboxEvent` rows in the same Postgres transaction as `RemediationAction` state updates.
  - Check idempotency **before** state preconditions so legitimate retries after an incident moves to `VERIFYING`/`RESOLVED` return `200 OK` with `action_replayed=true` instead of `409`.
  - Run 2+ stateless FastAPI replicas (`api-1`, `api-2`) behind an Nginx round-robin load balancer (`:8080`) and dispatch outbox events in a separate `cha-bagan-ops-worker` process using `FOR UPDATE SKIP LOCKED`.
- **Consequences:** Killing one API replica or stopping the worker mid-incident causes zero lost or duplicated actions.
