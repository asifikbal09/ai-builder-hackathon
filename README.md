# CHA-BAGAN OPS AI — Agentic AI Incident Commander for a Service Mesh

Full-stack implementation of **Part I (R1–R6, Scenarios A–H)** and **Part II (R7–R17, Scenarios I–R)** for **Kolapata Pay** (AI Builders Hackathon 2026).

> *In a Sylhet tea garden (cha bagan) the sardar runs the daily work, but the owner makes the big decisions. CHA-BAGAN OPS AI operates inside deterministic code guardrails, under human control.*

---

## Quick Start

### 1. Configure Environment
```bash
cp .env.example .env
# Optional: set GEMINI_API_KEY for live Gemini reasoning.
# Without a real key (or with REASONING_ADAPTER=rules), the platform runs deterministically offline.
```

### 2. Start the Stack
- **Standard 4-container stack** (Postgres + pgvector, FastAPI API `:8000`, Outbox Worker, Next.js Console `:3000`):
  ```bash
  docker compose up -d --build
  ```
- **Full HA + Live Observability Stack (R7, R13, R17)** — adds `backend-2`, Nginx round-robin LB (`:8080`), OTel Collector (`:4317/:4318`), Prometheus (`:9090`), Loki (`:3100`), and Tempo (`:3200`):
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.ha.yml up -d --build
  ```

### 3. Database Migration & Seed / Reset
```bash
# Apply 3NF schema migrations
docker compose exec backend alembic upgrade head

# Seed Kolapata Pay catalog (8 services, 8 mesh objects, 5 edge SLOs, global_kill_switch)
docker compose exec backend python -m scripts.seed_catalog

# Regenerate all 18 scenario fixtures (A–R)
cd backend && .venv/bin/python scripts/generate_fixtures.py
```

### 4. Access URLs
- **Operator Console (Next.js):** http://localhost:3000
- **API (Direct / HA Load Balancer):** http://localhost:8000 / http://localhost:8080
- **Interactive OpenAPI Docs:** http://localhost:8000/docs
- **Prometheus Metrics / UI:** http://localhost:8000/metrics · http://localhost:9090
- **Loki / Tempo:** http://localhost:3100/ready · http://localhost:3200/ready

---

## Demo Roles (Switchable in Top Bar)
- **SRE On-Call (`sre-oncall`):** Triage burn rate, run bounded agent, approve & verify recovery.
- **Platform Engineer (`sre-lead`):** Inspect mesh object/field diffs, GitOps self-heal protection & outbox.
- **Service Owner (`service-owner`):** Verify evidence links and confirm/correct/decline attributions.
- **Engineering Manager (`incident-commander`):** Track 30-day error budget, calibration metrics & PIR exports.

---

## AI Approach & 5-Layer Code Guardrails
- **Swappable Reasoning Port (`REASONING_ADAPTER=gemini|rules|fault`):** `GeminiReasoningAdapter` is wrapped in `CircuitBreakerReasoningAdapter` which trips on LLM outage and falls back to `RulesReasoningAdapter` in labelled degraded mode.
- **Code Guardrails outside the LLM** (`backend/app/domain/agent.py`):
  1. **Input (`flag_injection`):** Scans untrusted logs/commits/evidence for prompt injection and locks out mutations even at `L3`.
  2. **Budget (`budget_breach`):** Hard caps on steps, tokens, wall-clock time, and repeated identical plan loops.
  3. **Fault Containment:** Circuit breaker + safe error capture.
  4. **Output (`reject_output`):** Strict JSON schema, qualitative `uncertainty_band` (rejects invented `calibrated_probability`), and evidence-ID grounding.
  5. **Policy (`policy_deny`):** Allowlisted tools, `AutonomyLevel` (`L0`–`L3`), human approval checkpoints, and live Postgres `global_kill_switch`.

---

## Architecture, ADRs & Tests
- **Hexagonal Architecture (Ports & Adapters):** Enforced by `backend/tests/test_architecture.py` (domain core has zero framework/DB/HTTP/SDK imports).
- **5 ADRs:** [`docs/adrs/`](docs/adrs/) (Hexagonal Architecture, GitOps Self-Heal Safety, Code Guardrails, Dual-Path SLI & Burn Rate, Transactional Outbox & HA).
- **C4 Context & Container Diagram:** [`docs/architecture-c4.md`](docs/architecture-c4.md).
- **API Reference:** [`backend/context/api.md`](backend/context/api.md).
- **Run all checks:**
  ```bash
  cd backend && .venv/bin/mypy --ignore-missing-imports app tests scripts && .venv/bin/ruff check app tests scripts && .venv/bin/pytest -v
  cd frontend && pnpm lint && pnpm build
  ```

## Known Limitations
- GitOps revert execution is simulated locally via Transactional Outbox (`OUTBOX_WEBHOOK_URL` enables optional HTTP webhook delivery to an external receiver).
- `LiveTelemetryAdapter` queries live Prometheus/Loki/Tempo endpoints; request-level rows (`request_observations`) are populated by fixture replay while live mode evaluates aggregated metrics, logs, and traces.
