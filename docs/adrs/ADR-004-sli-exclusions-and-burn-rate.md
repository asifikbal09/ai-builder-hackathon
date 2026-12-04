# ADR-004: Dual-Path SLI, Configurable Exclusions & Multi-Window Burn Rate

- **Status:** Accepted
- **Context:** Raw dashboard error rates conflate failing canaries (Scenario B), Envoy `429/RL` rate-limit shedding (Scenario C), and retried attempts (Scenario D) with real user-visible failures, causing false pages or double-charged error budgets.
- **Decision:**
  - Compute user-visible SLI independently over **both** `request_observations` and `metric_series` using Strategy/Specification exclusion rules stored in Postgres `SloConfig` (never hard-coded).
  - Return per-rule removed counts and **counterfactual SLIs** so operators see the exact impact of every exclusion.
  - Evaluate the 4-tier ANDed multi-window burn-rate ladder (`14.4×`, `6×`, `3×`, `1×`) alongside a single-window rate and explicit `observed_only` vs `clean_prior` window assumptions (Errata #5).
- **Consequences:** Changing `SloConfig` via `PATCH /api/v1/slo/{service_id}` recomputes SLI, budget, and firing tiers immediately on the same stored data.
