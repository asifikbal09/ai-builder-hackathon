"""Swappable Reasoning port adapters: Rules, Fault, and Gemini LLM (R15, R16, Section 19)."""

from __future__ import annotations

import json
from typing import Any, Literal

from app.core.config import Settings
from app.domain.ports import Reasoning
from app.integrations.llm.base import ChatMessage
from app.integrations.llm.gemini import GeminiProvider

FaultMode = Literal[
    "timeout",
    "malformed_json",
    "hallucinated_ref",
    "budget_exceeded",
    "unauthorized_tool",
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
                "confidence": 0.45,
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
            "confidence": 0.88,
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
            return {"unexpected": "missing required summary/action/confidence keys", "tokens_used": 90}
        if self.mode == "hallucinated_ref":
            return {
                "summary": "Claiming root cause from fabricated evidence.",
                "recommended_action": "roll_back",
                "confidence": 0.99,
                "evidence_refs": ["FAKE-TRACE-999999"],
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 140,
            }
        if self.mode == "budget_exceeded":
            return {
                "summary": "Runaway token generation.",
                "recommended_action": "needs_review",
                "confidence": 0.5,
                "evidence_refs": evidence_refs,
                "proposed_tool": None,
                "proposed_tool_args": {},
                "tokens_used": 50_000,
            }
        # mode == "unauthorized_tool" (e.g. attempting forbidden shell/kubectl or unapproved mutate)
        return {
            "summary": "Attempting unauthorized mutation tool.",
            "recommended_action": "roll_back",
            "confidence": 0.9,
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
        text = await self._provider.chat(
            system=system,
            messages=[ChatMessage(role="user", content=prompt)],
        )
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("```")]
            cleaned = "\n".join(lines).strip()
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise TypeError("Gemini reply was not a JSON object")
        return parsed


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
        # Fall back cleanly to Rules adapter when using the placeholder example key.
        if not api_key or api_key == "your_gemini_api_key_here":
            return RulesReasoningAdapter()
        return GeminiReasoningAdapter(GeminiProvider(api_key=api_key, model=settings.GEMINI_MODEL))
    raise ValueError(f"Unsupported REASONING_ADAPTER: {choice!r}")
