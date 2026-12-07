"""Shared plumbing for the AI steps: choosing the provider, one validated JSON call, usage and cost.

Provider choice (`PROSPEKTOR_AI_PROVIDER`): `anthropic`, `openai` (any OpenAI-compatible server) or
`none`. Unset, it is Anthropic when an Anthropic key is set, else OpenAI-compatible when an OpenAI
key or `PROSPEKTOR_AI_BASE_URL` is set, else no model: every AI step then falls back to heuristics.
"""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel

from prospektor.ai.llm import (
    InvalidOutput,
    LLMClient,
    LLMError,
    LLMRefused,
    LLMTransient,
    Usage,
)
from prospektor.ai.prices import cost_usd as _cost_usd

__all__ = [
    "DEFAULT_CONCURRENCY",
    "DEFAULT_MODEL",
    "AIConfig",
    "AIUsage",
    "InvalidOutput",
    "LLMClient",
    "LLMError",
    "LLMRefused",
    "LLMTransient",
    "MissingAPIKey",
    "ai_config",
    "ask_json",
    "cost_usd",
    "make_client",
    "run_each",
]

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-haiku-4-5"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"  # only a starting point: set PROSPEKTOR_AI_MODEL for your server
DEFAULT_CONCURRENCY = 8
PROVIDERS = ("anthropic", "openai")
_OFF = ("none", "off", "disabled", "")


class MissingAPIKey(RuntimeError):
    """A step that cannot run on heuristics was asked for with no model configured."""


class AIConfig(BaseModel, frozen=True):
    provider: str
    model: str
    base_url: str | None = None
    api_key: str | None = None
    effort: str | None = None  # Anthropic `output_config.effort`, for models that take it

    def __repr__(self) -> str:  # the key never reaches a log line
        return f"AIConfig(provider={self.provider!r}, model={self.model!r}, base_url={self.base_url!r})"

    __str__ = __repr__


def _key(environ: Mapping[str, str], name: str) -> str | None:
    """`PROSPEKTOR_<NAME>` first, the provider's own unprefixed name as a fallback."""
    return environ.get(f"PROSPEKTOR_{name}") or environ.get(name) or None


def _provider(environ: Mapping[str, str]) -> str | None:
    asked = environ.get("PROSPEKTOR_AI_PROVIDER", "").strip().lower()
    if asked in PROVIDERS:
        return asked
    if asked not in _OFF and asked != "auto":
        logger.warning("PROSPEKTOR_AI_PROVIDER=%r is not one of %s; AI steps are off", asked, ", ".join(PROVIDERS))
        return None
    if asked and asked != "auto":
        return None
    if _key(environ, "ANTHROPIC_API_KEY"):
        return "anthropic"
    if _key(environ, "OPENAI_API_KEY") or environ.get("PROSPEKTOR_AI_BASE_URL"):
        return "openai"
    return None


def ai_config(environ: Mapping[str, str] | None = None) -> AIConfig | None:
    """The model this process may call, or None when none is configured."""
    environ = os.environ if environ is None else environ
    provider = _provider(environ)
    base_url = environ.get("PROSPEKTOR_AI_BASE_URL") or None
    effort = environ.get("PROSPEKTOR_AI_EFFORT") or None
    if provider == "anthropic":
        key = _key(environ, "ANTHROPIC_API_KEY")
        if not key:
            logger.warning("PROSPEKTOR_AI_PROVIDER=anthropic but no Anthropic key is set; AI steps are off")
            return None
        model = environ.get("PROSPEKTOR_AI_MODEL") or DEFAULT_MODEL
        return AIConfig(provider=provider, model=model, base_url=base_url, api_key=key, effort=effort)
    if provider == "openai":
        key = _key(environ, "OPENAI_API_KEY")
        if not key and not base_url:
            logger.warning("PROSPEKTOR_AI_PROVIDER=openai needs an OpenAI key or PROSPEKTOR_AI_BASE_URL; AI steps are off")
            return None
        model = environ.get("PROSPEKTOR_AI_MODEL") or DEFAULT_OPENAI_MODEL
        return AIConfig(provider=provider, model=model, base_url=base_url, api_key=key)
    return None


def client_for(config: AIConfig) -> LLMClient:
    if config.provider == "anthropic":
        import anthropic

        from prospektor.ai.anthropic_client import AnthropicClient

        sdk = anthropic.AsyncAnthropic(api_key=config.api_key, base_url=config.base_url)
        return AnthropicClient(sdk, config.model, effort=config.effort)
    from prospektor.ai.openai_compatible import DEFAULT_BASE_URL, OpenAICompatibleClient

    return OpenAICompatibleClient(config.model, base_url=config.base_url or DEFAULT_BASE_URL, api_key=config.api_key)


def make_client(environ: Mapping[str, str] | None = None) -> LLMClient | None:
    """The configured model client, or None: callers then use their heuristic fallback."""
    config = ai_config(environ)
    return client_for(config) if config else None


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float | None:
    """USD for these tokens, or None when the model has no known price (`prospektor.ai.prices`)."""
    return _cost_usd(model, input_tokens, output_tokens, cache_read, cache_write)


class AIUsage(BaseModel):
    """What one scoring or outreach run did and what it used."""

    model: str = DEFAULT_MODEL
    provider: str | None = None
    done: int = 0  # leads the model answered for: the billable unit
    heuristic: int = 0  # leads given the heuristic answer because the model was off or failed
    skipped: int = 0  # leads that did not qualify for the step
    failed: dict[str, str] = {}  # lead id -> why
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, used: Usage) -> None:
        self.requests += used.requests
        self.input_tokens += used.input_tokens
        self.output_tokens += used.output_tokens
        self.cache_read_tokens += used.cache_read_tokens
        self.cache_write_tokens += used.cache_write_tokens

    @property
    def tokens(self) -> Usage:
        return Usage(
            requests=self.requests,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens,
        )

    @property
    def cost_usd(self) -> float:
        """0.0 when the model has no known price."""
        cost = cost_usd(self.model, self.input_tokens, self.output_tokens, self.cache_read_tokens, self.cache_write_tokens)
        return cost or 0.0


def usage_for(client: LLMClient | None) -> AIUsage:
    if client is None:
        return AIUsage(model="heuristic")
    return AIUsage(model=client.model, provider=client.provider)


async def ask_json[T: BaseModel](client: LLMClient, system: str, user: str, schema: type[T], usage: AIUsage) -> T:
    """One structured call, validated against the schema and repaired once; its tokens land on `usage`."""
    try:
        result, used = await client.complete_json(system, user, schema)
    except InvalidOutput as error:
        usage.add(error.usage)
        raise
    usage.add(used)
    return result


async def run_each[T](
    items: list[T],
    wanted: Callable[[T], bool],
    work: Callable[[T], Awaitable[T]],
    lead_id: Callable[[T], str],
    usage: AIUsage,
    concurrency: int,
    fallback: Callable[[T, Exception], T | None] | None = None,
) -> list[T]:
    """Run work over the wanted items with bounded concurrency, keeping order.

    Unwanted items are counted as skipped. A failed item is recorded in `usage.failed` and comes
    back as `fallback` makes it (counted as heuristic), or unchanged. A refused key stops the batch.
    """
    limit = asyncio.Semaphore(concurrency)

    async def one(item: T) -> T:
        if not wanted(item):
            usage.skipped += 1
            return item
        async with limit:
            try:
                result = await work(item)
            except LLMRefused:
                raise
            except (LLMError, InvalidOutput) as error:
                usage.failed[lead_id(item)] = f"{type(error).__name__}: {error}"[:200]
                replaced = fallback(item, error) if fallback else None
                if replaced is None:
                    return item
                usage.heuristic += 1
                return replaced
            usage.done += 1
            return result

    return list(await asyncio.gather(*(one(item) for item in items)))
