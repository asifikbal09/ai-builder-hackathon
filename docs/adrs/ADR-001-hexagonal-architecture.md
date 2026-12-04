# ADR-001: Hexagonal Architecture (Ports and Adapters)

- **Status:** Accepted
- **Context:** CHA-BAGAN OPS AI must swap fixture telemetry for live Prometheus/Loki/Tempo, swap Gemini LLM for deterministic Rules or Fault adapters, and keep SLO/attribution/safety/lifecycle logic deterministic and testable without infrastructure.
- **Decision:** Place all pure domain logic in `backend/app/domain/` (`observe.py`, `burn_rate.py`, `correlate.py`, `attribute.py`, `agent.py`, `remediation.py`, `lifecycle.py`, `learn.py`) with **zero** imports of FastAPI, SQLAlchemy, HTTP clients, or LLM SDKs. Define ports in `backend/app/domain/ports.py` and enforce the boundary via `backend/tests/test_architecture.py` in CI.
- **Consequences:** Adapters (`FixtureTelemetryAdapter` / `LiveTelemetryAdapter`, `RulesReasoningAdapter` / `GeminiReasoningAdapter` / `FaultReasoningAdapter`) swap purely via environment config (`TELEMETRY_ADAPTER`, `REASONING_ADAPTER`).
