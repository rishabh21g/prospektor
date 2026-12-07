"""How `worker-enrich` reaches the platform's providers: each behind its gate and its circuit flag.

The model client and the verifier are the process's; a task wraps them, so what a call met (a refused
key, a rate limit, a full bucket) is known to the task that made it.
"""

from functools import lru_cache
from typing import Any

from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from prospektor.ai.llm import JsonCompletion, LLMClient, LLMRefused, LLMResult, LLMTransient
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.tasks.limits import Busy, Circuit, ProviderGate
from prospektor.verify.provider import Verifier
from prospektor.workers.runtime import Runtime

MODEL = "anthropic"  # the bucket and circuit name of the model provider, whichever it is
SCORING_UNAVAILABLE = "scoring_unavailable"
VERIFIER_UNAVAILABLE = "verifier_unavailable"


class EnrichSettings(BaseSettings):
    """The enrich worker's settings, scoring's among them."""

    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    ai_concurrency: int = 8
    ai_rate_per_s: float = 20.0  # a TARGET: the account's limit is not known
    ai_max_tokens: int = 600
    verify_concurrency: int = 10
    verify_rate_per_s: float = 50.0
    find_concurrency: int = 5
    find_rate_per_s: float = 5.0  # an ESTIMATE until a finder's limit is read


@lru_cache
def get_enrich_settings() -> EnrichSettings:
    return EnrichSettings()


def _limits(settings: EnrichSettings, kind: str) -> tuple[float, int]:
    return getattr(settings, f"{kind}_rate_per_s"), getattr(settings, f"{kind}_concurrency")


def gate(runtime: Runtime, source: str, kind: str) -> ProviderGate:
    """The process's gate for a provider, made on first use. `kind` is `ai`, `verify` or `find`."""
    if source not in runtime.gates:
        per_second, concurrency = _limits(get_enrich_settings(), kind)
        runtime.gates[source] = ProviderGate(source, runtime.limiter, per_second=per_second, concurrency=concurrency)
    return runtime.gates[source]


def circuit(runtime: Runtime) -> Circuit:
    return Circuit(runtime.keys)


def is_refusal(error: BaseException) -> bool:
    """The model provider refused the platform's key: every call would fail the same way."""
    return isinstance(error, LLMRefused)


class WatchedModel(JsonCompletion):
    """One task's view of the model client: every request goes through the gate with the output cap.

    `transient` is the rate limit, server error or lost connection a request ended in, which the
    scoring code would otherwise record as a failed lead: the task reads it to be tried again instead.
    """

    def __init__(self, client: LLMClient, gate: ProviderGate, max_tokens: int):
        self.client = client
        self.gate = gate
        self.max_tokens = max_tokens
        self.provider = client.provider
        self.model = client.model
        self.transient: Exception | None = None

    async def complete(
        self, system: str, prompt: str, *, max_tokens: int, json_schema: type[BaseModel] | None = None
    ) -> LLMResult:
        async with self.gate.slot():
            try:
                return await self.client.complete(
                    system, prompt, max_tokens=min(max_tokens, self.max_tokens), json_schema=json_schema
                )
            except LLMTransient as error:
                self.transient = error
                raise


class GatedVerifier:
    """One task's view of the verifier. A call the gate put off reads as no answer, and `busy` says so."""

    def __init__(self, verifier: Verifier, gate: ProviderGate):
        self.name = verifier.name
        self.busy: Busy | None = None
        self._verifier = verifier
        self._gate = gate

    async def verify(self, email: str) -> str:
        try:
            async with self._gate.slot():
                return await self._verifier.verify(email)
        except Busy as busy:
            self.busy = busy
            raise

    async def aclose(self) -> None:
        """The verifier is the process's: a task does not close it."""


def finder_gate(runtime: Runtime, finder: Any) -> ProviderGate:
    """A finder's own gate: the limits its spec declares, else the `find` settings."""
    limit = getattr(getattr(finder, "spec", None), "rate_limit", None)
    if limit is None:
        return gate(runtime, finder.name, "find")
    if finder.name not in runtime.gates:
        runtime.gates[finder.name] = ProviderGate(
            finder.name, runtime.limiter, per_second=limit.requests_per_second, concurrency=limit.concurrency
        )
    return runtime.gates[finder.name]


class GatedFinder:
    """The finder behind its gate. A call the gate put off is a find that gave no answer.

    With a circuit, a refused platform key switches this finder off for every worker for a minute;
    the chain carries on with the next one.
    """

    def __init__(self, finder: Any, gate: ProviderGate, circuit: Circuit | None = None):
        self.name = finder.name
        self.personal = getattr(finder, "personal", False)
        self._finder = finder
        self._gate = gate
        self._circuit = circuit

    async def find(self, domain: str, ctx: Any) -> list[Any]:
        if self._circuit and await self._circuit.reason(self.name):
            raise SourceError(f"{self.name} is switched off for a minute", retry=True)
        try:
            async with self._gate.slot():
                return await self._finder.find(domain, ctx)
        except SourceRejected as refused:
            if self._circuit:
                await self._circuit.open(self.name, str(refused))
            raise
