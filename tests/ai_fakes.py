"""A model client for tests: answers from a function, counts what it was asked. No network."""

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from prospektor.ai.llm import JsonCompletion, LLMResult, Usage

Reply = Callable[[str, str, int], Any]  # (system, prompt, nth call) -> dict, list, str or Exception


class FakeLLM(JsonCompletion):
    provider = "fake"

    def __init__(self, reply: Reply | Any, model: str = "fake-model", usage: Usage | None = None):
        self.model = model
        self.calls: list[dict[str, Any]] = []
        self._reply = reply if callable(reply) else (lambda system, prompt, nth: reply)
        self._usage = usage or Usage(requests=1, input_tokens=100, output_tokens=20)

    async def complete(
        self, system: str, prompt: str, *, max_tokens: int, json_schema: type[BaseModel] | None = None
    ) -> LLMResult:
        self.calls.append({"system": system, "prompt": prompt, "max_tokens": max_tokens, "json_schema": json_schema})
        answer = self._reply(system, prompt, len(self.calls) - 1)
        if isinstance(answer, Exception):
            raise answer
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return LLMResult(text=text, usage=self._usage)
