# CHA-BAGAN OPS AI

Agentic AI Incident Commander for a Service Mesh — **AI Builders Hackathon 2026** (Kolapata Pay domain).

## Project Structure

```text
.
├── backend/              # FastAPI + Async SQLAlchemy + Alembic + pgvector + Hexagonal domain core
│   ├── app/
│   │   ├── api/v1/       # Versioned HTTP routers
│   │   ├── core/         # Settings (pydantic-settings) and Section 12 error handlers
│   │   ├── db/           # Async SQLAlchemy engine, session, Base
│   │   ├── domain/       # Pure Hexagonal core & Protocol ports (zero framework/SDK imports)
│   │   ├── integrations/ # Swappable adapters (Gemini LLM, telemetry, remediation)
│   │   └── modules/      # Feature modules (models, schemas, repositories, services, controllers)
│   ├── alembic/          # Async database migrations
│   └── tests/            # Architecture boundary & API tests
├── frontend/             # Next.js (App Router, TypeScript, Tailwind) operator console
├── docker-compose.yml    # PostgreSQL (pgvector:pg17), FastAPI backend, Next.js frontend
└── .env.example          # Placeholder environment configuration
```

## Quick Start

1. Copy the environment template and set your `GEMINI_API_KEY`:
   ```bash
   cp .env.example .env
   ```
2. Start the full stack with Docker Compose:
   ```bash
   docker compose up --build
   ```
   - Backend API: `http://localhost:8000/health` (`http://localhost:8000/ready` for DB + `pgvector`)
   - Frontend UI: `http://localhost:3000`

### Local Development & Tests

```bash
# Backend tests & lint
cd backend && uv sync && uv run pytest -v && uv run ruff check app tests

# Frontend build
cd frontend && pnpm install && pnpm run build
```
