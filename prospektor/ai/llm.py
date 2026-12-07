"""The provider-neutral model client: one completion in, text and token usage out.

Adapters (`anthropic_client.py`, `openai_compatible.py`) implement `complete`; `JsonCompletion`
builds `complete_json` on top of it, so a wrapper that gates `complete` gates every request.
"""

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from prospektor.ai.json_extract import extract_json


class Usage(BaseModel):
    """Tokens one or more requests used, the same names whatever the provider calls them."""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(**{name: getattr(self, name) + getattr(other, name) for name in Usage.model_fields})


class LLMResult(BaseModel):
    text: str
    usage: Usage = Usage()
    # Normalised: "end" when the model finished, "length" when it hit max_tokens, else the provider's word.
    stop: str = "end"


class LLMError(RuntimeError):
    """A request failed for this input only; the next one may succeed."""


class LLMTransient(LLMError):
    """Rate limit, server error, timeout or lost connection: worth trying again later."""


class LLMRefused(LLMError):
    """The provider refused the credential: every request would fail the same way."""


class InvalidOutput(ValueError):
    """The model's answer did not match the schema, or it stopped before finishing."""

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()  # what the failed attempts cost


@runtime_checkable
class LLMClient(Protocol):
    provider: str
    model: str

    async def complete(
        self, system: str, prompt: str, *, max_tokens: int, json_schema: type[BaseModel] | None = None
    ) -> LLMResult:
        """`system` is stable per task and may be cached; `prompt` is this request's own input."""
        ...

    async def complete_json[T: BaseModel](
        self, system: str, prompt: str, schema: type[T], *, max_tokens: int = ...
    ) -> tuple[T, Usage]: ...


_REPAIR = (
    "\n\nYour previous answer could not be used: {error}\n"
    "Answer again with only the JSON object, matching the schema exactly."
)
DEFAULT_JSON_MAX_TOKENS = 2048


def parse_as[T: BaseModel](text: str, schema: type[T]) -> T:
    """Tolerant parse: fences and prose around the JSON are ignored, the shape is then validated."""
    found = extract_json(text)
    if found is None:
        raise InvalidOutput("no JSON object in the answer")
    try:
        return schema.model_validate(found)
    except ValidationError as error:
        raise InvalidOutput(_brief(error)) from error


def _brief(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, item['loc'])) or 'answer'}: {item['msg']}" for item in error.errors()[:5])


class JsonCompletion:
    """`complete_json` for any class with `complete`: parse, validate, and one repair attempt."""

    async def complete(self, system: str, prompt: str, *, max_tokens: int, json_schema: Any = None) -> LLMResult:
        raise NotImplementedError

    async def complete_json[T: BaseModel](
        self, system: str, prompt: str, schema: type[T], *, max_tokens: int = DEFAULT_JSON_MAX_TOKENS
    ) -> tuple[T, Usage]:
        used = Usage()
        asked = prompt
        for attempt in range(2):
            result = await self.complete(system, asked, max_tokens=max_tokens, json_schema=schema)
            used += result.usage
            try:
                if result.stop != "end":
                    raise InvalidOutput(f"stopped with {result.stop}")
                return parse_as(result.text, schema), used
            except InvalidOutput as error:
                if attempt:
                    raise InvalidOutput(str(error), used) from error
                asked = prompt + _REPAIR.format(error=error)
        raise AssertionError("unreachable")
