# CHA-BAGAN OPS AI — C4 Architecture Diagrams

## Level 1: System Context

```mermaid
flowchart LR
  SRE["SRE On-Call / Platform Eng / Service Owner / Eng Manager"]
  UI["CHA-BAGAN OPS AI<br/>(Next.js Operator Console + HA FastAPI)"]
  OBS["Observability Stack<br/>(OTel Collector, Prometheus, Loki, Tempo / Fixtures)"]
  GIT["GitOps & Change Sources<br/>(Git, Argo CD, K8s Audit, Feature Flags)"]
  LLM["Gemini LLM API<br/>(with Circuit Breaker -> Rules Fallback)"]

  SRE -->|"Reviews incidents, approves/edits plans, closes verified incidents"| UI
  UI -->|"Queries metrics, logs, traces (PromQL/LogQL/TraceQL)"| OBS
  UI -->|"Reads change history & emits GitOps revert PRs via Outbox"| GIT
  UI -->|"Structured reasoning inside 5 code guardrails"| LLM
```

## Level 2: Container Architecture

```mermaid
flowchart TD
  Browser["Operator Browser"] --> Web["Next.js 16 Operator Console (:3000)"]
  Web --> LB["Nginx Round-Robin LB (:8080)"]
  LB --> API1["FastAPI Replica api-1 (:8000)"]
  LB --> API2["FastAPI Replica api-2 (:8000)"]

  API1 --> DB[("PostgreSQL 17 + pgvector<br/>3NF Schema + Outbox + Idempotency + AuditStore")]
  API2 --> DB

  Worker["cha-bagan-ops-worker<br/>(SKIP LOCKED Outbox Dispatcher)"] --> DB
  Worker -->|"Optional HTTP Webhook"| External["GitOps / Notification Receiver"]

  OTel["OTel Collector (:4317/:4318)"] --> Prom["Prometheus (:9090)<br/>+ 3 Platform Self-Alerts"]
  OTel --> Loki["Loki (:3100)"]
  OTel --> Tempo["Tempo (:3200)"]
  Prom -->|"Scrapes /metrics"| API1
  Prom -->|"Scrapes /metrics"| API2
```
