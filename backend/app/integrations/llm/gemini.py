import logging

from google import genai
from google.genai import errors, types

from app.core.exceptions.errors import LLMUnavailableError
from app.integrations.llm.base import ChatMessage, LLMReply, ToolRunner, ToolSpec

ROLES = {"user": "user", "assistant": "model"}
MAX_TOOL_ROUNDS = 5

logger = logging.getLogger("uvicorn.error")


def to_contents(messages: list[ChatMessage]) -> list[types.Content]:
    return [
        types.Content(
            role=ROLES[m.role],
            parts=[types.Part.from_text(text=m.content)],
        )
        for m in messages
    ]


def to_gemini_tools(tools: list[ToolSpec]) -> types.ToolListUnion:
    declarations = [
        types.FunctionDeclaration(
            name=t.name,
            description=t.description,
            parameters=types.Schema.model_validate(t.parameters) if t.parameters else None,
        )
        for t in tools
    ]
    return [types.Tool(function_declarations=declarations)]


class GeminiProvider:
    def __init__(self, api_key: str, model: str) -> None:
        self.client = genai.Client(api_key=api_key)
        self.model = model

    async def chat_with_usage(self, system: str, messages: list[ChatMessage]) -> tuple[str, int]:
        try:
            response = await self.client.aio.models.generate_content(
                model=self.model,
                contents=to_contents(messages),
                config=types.GenerateContentConfig(system_instruction=system),
            )
        except errors.APIError as exc:
            logger.warning("Gemini API error: %s", exc)
            raise LLMUnavailableError(str(exc)) from exc

        usage = getattr(response, "usage_metadata", None)
        total_tokens = int(getattr(usage, "total_token_count", 0) or 0) if usage is not None else 0
        if total_tokens <= 0 and usage is not None:
            prompt_t = int(getattr(usage, "prompt_token_count", 0) or 0)
            cand_t = int(getattr(usage, "candidates_token_count", 0) or 0)
            total_tokens = prompt_t + cand_t
        return response.text or "", total_tokens

    async def chat(self, system: str, messages: list[ChatMessage]) -> str:
        text, _ = await self.chat_with_usage(system=system, messages=messages)
        return text

    async def chat_with_tools(
        self,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
        run_tool: ToolRunner,
    ) -> LLMReply:
        contents = to_contents(messages)
        called: list[str] = []
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=to_gemini_tools(tools),
        )
        for _ in range(MAX_TOOL_ROUNDS):
            try:
                response = await self.client.aio.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
            except errors.APIError as exc:
                logger.warning("Gemini API error during tool call: %s", exc)
                raise LLMUnavailableError(str(exc)) from exc

            if not response.function_calls:
                return LLMReply(text=response.text or "", tool_calls=called)

            if response.candidates and response.candidates[0].content is not None:
                contents.append(response.candidates[0].content)
            response_parts = []
            for fc in response.function_calls:
                fc_name = fc.name or ""
                args = dict(fc.args or {})
                called.append(fc_name)
                result = await run_tool(fc_name, args)
                response_parts.append(
                    types.Part.from_function_response(name=fc_name, response=result)
                )
            contents.append(types.Content(role="user", parts=response_parts))

        return LLMReply(text="", tool_calls=called)
