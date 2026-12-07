"""`LLMClient` on Anthropic's Messages API, through the official SDK."""

from typing import Any

import anthropic
from pydantic import BaseModel

from prospektor.ai.llm import (
    JsonCompletion,
    LLMError,
    LLMRefused,
    LLMResult,
    LLMTransient,
    Usage,
)

_STOPS = {"end_turn": "end", "stop_sequence": "end", "max_tokens": "length"}


def _usage(raw: Any) -> Usage:
    return Usage(
        requests=1,
        input_tokens=raw.input_tokens or 0,
        output_tokens=raw.output_tokens or 0,
        cache_read_tokens=getattr(raw, "cache_read_input_tokens", None) or 0,
        cache_write_tokens=getattr(raw, "cache_creation_input_tokens", None) or 0,
    )


def _translated(error: anthropic.APIError) -> LLMError:
    if isinstance(error, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return LLMRefused(f"{type(error).__name__}: {error}")
    if isinstance(error, anthropic.APIConnectionError | anthropic.RateLimitError):
        return LLMTransient(f"{type(error).__name__}: {error}")
    if isinstance(error, anthropic.APIStatusError) and error.status_code >= 500:
        return LLMTransient(f"{type(error).__name__}: {error}")
    return LLMError(f"{type(error).__name__}: {error}")


class AnthropicClient(JsonCompletion):
    provider = "anthropic"

    def __init__(self, sdk: anthropic.AsyncAnthropic, model: str, effort: str | None = None):
        self.sdk = sdk
        self.model = model
        self._effort = effort  # sent only when set: older models reject the field

    async def complete(
        self, system: str, prompt: str, *, max_tokens: int, json_schema: type[BaseModel] | None = None
    ) -> LLMResult:
        output: dict[str, Any] = {"effort": self._effort} if self._effort else {}
        if json_schema is not None:
            output["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(json_schema)}
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            # The task's instructions and knowledge are the same on every call: cached as one prefix.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": prompt}],
        }
        if output:
            request["output_config"] = output
        try:
            response = await self.sdk.messages.create(**request)
        except anthropic.APIError as error:
            raise _translated(error) from error
        text = "".join(block.text for block in response.content if block.type == "text")
        stop = _STOPS.get(response.stop_reason or "", response.stop_reason or "unknown")
        return LLMResult(text=text, usage=_usage(response.usage), stop=stop)
