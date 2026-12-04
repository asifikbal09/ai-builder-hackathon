# ADR-003: Code-Enforced Guardrails Outside the Language Model

- **Status:** Accepted
- **Context:** Prompts are not security boundaries. Untrusted telemetry (proxy logs, commit messages, PR text, span attributes) can contain prompt injections (Scenario Q), and LLMs can hallucinate evidence IDs, invent calibrated probabilities, or loop on identical plans (Scenario R).
- **Decision:** Enforce **5 deterministic code guardrail layers** outside the LLM in `backend/app/domain/agent.py`:
  1. **Input (`flag_injection`):** Regex/pattern scanner flags untrusted telemetry and locks out mutating tools even at `L3`.
  2. **Budget (`budget_breach`):** Hard caps on steps, tokens, wall-clock duration, and repeated identical plan loops.
  3. **Fault Containment (`CircuitBreakerReasoningAdapter` + `reject_output`):** Opens a circuit breaker on LLM outage and falls back to `RulesReasoningAdapter` in labelled degraded mode.
  4. **Output (`reject_output`):** Strict JSON schema validation, qualitative `uncertainty_band` (explicitly rejecting invented `calibrated_probability`), and evidence-ID grounding against the real store.
  5. **Policy (`policy_deny`):** `TOOL_ALLOWLIST`, `AutonomyLevel` (`L0`–`L3`), human approval checkpoints, and live Postgres `global_kill_switch`.
- **Consequences:** No model output can ever bypass safety guards, raise autonomy, or execute unallowlisted tools.
