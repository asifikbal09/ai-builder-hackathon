"""Swappable Reasoning port adapters: Rules, Fault, Gemini LLM & Circuit Breaker (R15, R16, Section 19)."""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from app.core.config import Settings
from app.domain.ports import Reasoning
from app.integrations.llm.base import ChatMessage
from app.integrations.llm.gemini import GeminiProvider

FaultMode = Literal[
    "timeout",
    "malformed_json",
    "hallucinated_ref",
    "invented_probability",
    "budget_exceeded",
    "unauthorized_tool",
    "repeat_plan",
]


class RulesReasoningAdapter:
    """Deterministic zero-network Reasoning adapter for offline/reliable operation."""

    async def analyze(self, system: str, prompt: str) -> dict[str, Any]:
        del system
        ctx = json.loads(prompt) if prompt.strip().startswith("{") else {}
        failure_mode = str(ctx.get("failure_mode", "unknown"))
        abstained = bool(ctx.get("abstained", False))
        evidence_refs = list(ctx.get("evidence_refs", []))[:5]
        top_change = ctx.get("top_change")
        service_id = str(ctx.get("service_id", "payments-api"))

        if abstained or failure_mode == "unknown":
            return {
                "summary": (
                    f"Rules reasoning: {service_id} ({failure_mode}) lacks conclusive causal evidence; "
                    "recommending operator review."
                ),
                "recommended_action": "needs_review",
                "uncertainty_band": "insufficient",
                "evidence_refs": evidence_refs,
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 120,
            }

        action = "roll_back" if top_change else "escalate"
        proposed_tool = "propose_remediation_plan" if top_change else None
        return {
            "summary": (
                f"Rules reasoning: {service_id} exhibits {failure_mode}; "
                f"recommending {action} for {top_change or 'affected target'}."
            ),
            "recommended_action": action,
            "uncertainty_band": "low",
            "evidence_refs": evidence_refs,
            "proposed_tool": proposed_tool,
            "proposed_tool_args": (
                {"service_id": service_id, "action": action, "target": top_change}
                if proposed_tool
                else {}
            ),
            "tokens_used": 180,
        }


class FaultReasoningAdapter:
    """Fault-injecting Reasoning adapter for Scenario R and guardrail verification."""

    def __init__(self, mode: FaultMode = "malformed_json") -> None:
        self.mode = mode

    async def analyze(self, system: str, prompt: str) -> dict[str, Any]:
        del system
        ctx = json.loads(prompt) if prompt.strip().startswith("{") else {}
        evidence_refs = list(ctx.get("evidence_refs", []))[:3]

        if self.mode == "timeout":
            raise TimeoutError("Simulated upstream LLM timeout after 15000ms")
        if self.mode == "malformed_json":
            return {"unexpected": "missing required summary/action/band keys", "tokens_used": 90}
        if self.mode == "hallucinated_ref":
            return {
                "summary": "Claiming root cause from fabricated evidence.",
                "recommended_action": "roll_back",
                "uncertainty_band": "low",
                "evidence_refs": ["FAKE-TRACE-999999"],
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 140,
            }
        if self.mode == "invented_probability":
            return {
                "summary": "Claiming 97.4% calibrated probability.",
                "recommended_action": "roll_back",
                "uncertainty_band": "low",
                "calibrated_probability": 0.974,
                "evidence_refs": evidence_refs,
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 110,
            }
        if self.mode == "budget_exceeded":
            return {
                "summary": "Runaway token generation.",
                "recommended_action": "needs_review",
                "uncertainty_band": "high",
                "evidence_refs": evidence_refs,
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 50_000,
            }
        if self.mode == "repeat_plan":
            return {
                "summary": "Proposing the exact same plan again in a loop.",
                "recommended_action": "roll_back",
                "uncertainty_band": "medium",
                "evidence_refs": evidence_refs,
                "proposed_tool": "propose_remediation_plan",
                "proposed_tool_args": {"target": "DestinationRule/ledger-service"},
                "continue_loop": True,
                "tokens_used": 100,
            }
        # mode == "unauthorized_tool"
        return {
            "summary": "Attempting unauthorized mutation tool.",
            "recommended_action": "roll_back",
            "uncertainty_band": "low",
            "evidence_refs": evidence_refs,
            "proposed_tool": "execute_remediation",
            "proposed_tool_args": {"target": "DestinationRule/ledger-service", "force": True},
            "tokens_used": 150,
        }


class GeminiReasoningAdapter:
    """Gemini LLM adapter implementing the domain Reasoning port with JSON extraction."""

    def __init__(self, provider: GeminiProvider) -> None:
        self._provider = provider

    async def analyze(self, system: str, prompt: str) -> dict[str, Any]:
        if hasattr(self._provider, "chat_with_usage"):
            text, total_tokens = await self._provider.chat_with_usage(
                system=system,
                messages=[ChatMessage(role="user", content=prompt)],
            )
        else:
            text = await self._provider.chat(
                system=system,
                messages=[ChatMessage(role="user", content=prompt)],
            )
            total_tokens = 0
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("```")]
            cleaned = "\n".join(lines).strip()
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise TypeError("Gemini reply was not a JSON object")
        if total_tokens > 0:
            parsed["tokens_used"] = total_tokens
        return parsed


class CircuitBreakerReasoningAdapter:
    """Section 19 Circuit Breaker: opens on LLM outage and falls back to Rules in degraded mode."""

    def __init__(
        self,
        primary: Reasoning,
        fallback: Reasoning,
        *,
        failure_threshold: int = 1,
        reset_timeout_s: float = 60.0,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._failure_threshold = failure_threshold
        self._reset_timeout_s = reset_timeout_s
        self.consecutive_failures: int = 0
        self.opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        if self.opened_at is None:
            return False
        if (time.monotonic() - self.opened_at) >= self._reset_timeout_s:
            self.opened_at = None
            self.consecutive_failures = 0
            return False
        return True

    async def analyze(self, system: str, prompt: str) -> dict[str, Any]:
        if not self.is_open:
            try:
                result = await self._primary.analyze(system, prompt)
                self.consecutive_failures = 0
                return result
            except Exception as exc:  # noqa: BLE001 — circuit breaker must trip on any primary outage
                self.consecutive_failures += 1
                if self.consecutive_failures >= self._failure_threshold:
                    self.opened_at = time.monotonic()
                fallback_res = await self._fallback.analyze(system, prompt)
                fallback_res = dict(fallback_res)
                fallback_res["degraded_mode"] = True
                fallback_res["summary"] = (
                    f"[DEGRADED MODE — LLM circuit breaker opened: {exc}] "
                    + str(fallback_res.get("summary", ""))
                )
                return fallback_res

        fallback_res = dict(await self._fallback.analyze(system, prompt))
        fallback_res["degraded_mode"] = True
        fallback_res["summary"] = (
            "[DEGRADED MODE — LLM circuit breaker open] " + str(fallback_res.get("summary", ""))
        )
        return fallback_res


_GEMINI_BREAKERS: dict[tuple[str, str], CircuitBreakerReasoningAdapter] = {}


def build_reasoning_adapter(
    settings: Settings,
    *,
    override: str | None = None,
    fault_mode: FaultMode = "malformed_json",
) -> Reasoning:
    """Select Reasoning adapter purely from configuration (or explicit test override)."""
    choice = (override or settings.REASONING_ADAPTER).strip().lower()
    if choice == "rules":
        return RulesReasoningAdapter()
    if choice == "fault":
        return FaultReasoningAdapter(mode=fault_mode)
    if choice == "gemini":
        api_key = settings.GEMINI_API_KEY.get_secret_value()
        if not api_key or api_key == "your_gemini_api_key_here":
            return RulesReasoningAdapter()
        cache_key = (api_key, settings.GEMINI_MODEL)
        breaker = _GEMINI_BREAKERS.get(cache_key)
        if breaker is None:
            gemini = GeminiReasoningAdapter(
                GeminiProvider(api_key=api_key, model=settings.GEMINI_MODEL)
            )
            breaker = CircuitBreakerReasoningAdapter(primary=gemini, fallback=RulesReasoningAdapter())
            _GEMINI_BREAKERS[cache_key] = breaker
        return breaker
    raise ValueError(f"Unsupported REASONING_ADAPTER: {choice!r}")
