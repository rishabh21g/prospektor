"""`LLMClient` on any OpenAI-compatible `/chat/completions`: OpenAI, OpenRouter, Groq, Ollama, LM Studio.

Plain httpx, no SDK. Servers differ in what they accept, so a field a server rejects once
(`response_format`, `max_tokens`) is dropped or renamed for the rest of the client's life.
"""

import json
from typing import Any

import httpx
from pydantic import BaseModel

from prospektor.ai.llm import (
    JsonCompletion,
    LLMError,
    LLMRefused,
    LLMResult,
    LLMTransient,
    Usage,
)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TIMEOUT_S = 60.0
_STOPS = {"stop": "end", "length": "length", "content_filter": "refusal"}
_JSON_INSTRUCTION = "\n\nReply with only a JSON object (no prose, no code fence) that matches this JSON Schema:\n{schema}"


def _usage(raw: dict[str, Any] | None) -> Usage:
    raw = raw or {}
    cached = int((raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    prompt = int(raw.get("prompt_tokens") or 0)
    # Normalised to Anthropic's meaning: input_tokens are the ones not served from a cache.
    return Usage(
        requests=1,
        input_tokens=max(prompt - cached, 0),
        output_tokens=int(raw.get("completion_tokens") or 0),
        cache_read_tokens=cached,
    )


def _content(body: dict[str, Any]) -> tuple[str, str]:
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = message.get("content") or ""
    if isinstance(text, list):  # some servers return content parts
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    reason = choice.get("finish_reason") or "stop"
    return str(text), _STOPS.get(reason, reason)


class OpenAICompatibleClient(JsonCompletion):
    provider = "openai"

    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        http: httpx.AsyncClient | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._http = http or httpx.AsyncClient(timeout=timeout_s)
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._json_mode = True
        self._length_field = "max_tokens"

    def _body(self, system: str, prompt: str, max_tokens: int, json_schema: type[BaseModel] | None) -> dict[str, Any]:
        if json_schema is not None:
            system += _JSON_INSTRUCTION.format(schema=json.dumps(json_schema.model_json_schema(), separators=(",", ":")))
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            self._length_field: max_tokens,
        }
        if json_schema is not None and self._json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def _adapted(self, response: httpx.Response) -> bool:
        """After a 400, drop or rename the field the server named. True when a retry is worth it."""
        said = response.text.lower()
        if self._json_mode and "response_format" in said:
            self._json_mode = False
            return True
        if self._length_field == "max_tokens" and "max_completion_tokens" in said:
            self._length_field = "max_completion_tokens"
            return True
        return False

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        try:
            return await self._http.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers)
        except (httpx.TimeoutException, httpx.TransportError) as error:
            raise LLMTransient(f"{type(error).__name__}: {error}") from error

    async def complete(
        self, system: str, prompt: str, *, max_tokens: int, json_schema: type[BaseModel] | None = None
    ) -> LLMResult:
        response = await self._post(self._body(system, prompt, max_tokens, json_schema))
        for _ in range(2):  # at most one retry for each field a server may reject
            if response.status_code != 400 or not self._adapted(response):
                break
            response = await self._post(self._body(system, prompt, max_tokens, json_schema))
        _raise_for(response)
        try:
            body = response.json()
        except ValueError as error:
            raise LLMTransient("the server's answer was not JSON") from error
        text, stop = _content(body)
        return LLMResult(text=text, usage=_usage(body.get("usage")), stop=stop)

    async def aclose(self) -> None:
        await self._http.aclose()


def _raise_for(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    detail = f"HTTP {status}: {response.text[:200]}"
    if status in (401, 403):
        raise LLMRefused(detail)
    if status in (408, 409, 429) or status >= 500:
        raise LLMTransient(detail)
    raise LLMError(detail)
