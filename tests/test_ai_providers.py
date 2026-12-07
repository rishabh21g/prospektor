"""The provider layer: choosing a provider from the environment, the two adapters on mock transports,
reading JSON out of a model's answer, and the repair retry. No network."""

import asyncio
import json

import anthropic
import httpx
import httpx2
import pytest
from ai_fakes import FakeLLM
from pydantic import BaseModel, Field

from prospektor.ai.anthropic_client import AnthropicClient
from prospektor.ai.client import DEFAULT_MODEL, DEFAULT_OPENAI_MODEL, ai_config, make_client
from prospektor.ai.json_extract import extract_json
from prospektor.ai.llm import InvalidOutput, LLMError, LLMRefused, LLMTransient, Usage
from prospektor.ai.openai_compatible import OpenAICompatibleClient
from prospektor.ai.prices import cost_usd


class Answer(BaseModel):
    score: int = Field(ge=0, le=100)
    reason: str


# --- choosing the provider -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "environ, provider, model",
    [
        ({}, None, None),
        ({"PROSPEKTOR_ANTHROPIC_API_KEY": "sk-ant"}, "anthropic", DEFAULT_MODEL),
        ({"ANTHROPIC_API_KEY": "sk-ant"}, "anthropic", DEFAULT_MODEL),
        ({"OPENAI_API_KEY": "sk"}, "openai", DEFAULT_OPENAI_MODEL),
        ({"PROSPEKTOR_AI_BASE_URL": "http://localhost:11434/v1", "PROSPEKTOR_AI_MODEL": "llama3.1:8b"}, "openai", "llama3.1:8b"),
        # Both keys: Anthropic, unless the provider is named.
        ({"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"}, "anthropic", DEFAULT_MODEL),
        ({"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o", "PROSPEKTOR_AI_PROVIDER": "openai"}, "openai", DEFAULT_OPENAI_MODEL),
        ({"ANTHROPIC_API_KEY": "a", "PROSPEKTOR_AI_PROVIDER": "none"}, None, None),
        ({"ANTHROPIC_API_KEY": "a", "PROSPEKTOR_AI_PROVIDER": "gemini"}, None, None),
        ({"PROSPEKTOR_AI_PROVIDER": "anthropic"}, None, None),
        ({"PROSPEKTOR_AI_PROVIDER": "openai"}, None, None),
    ],
)
def test_the_provider_is_chosen_from_the_environment(environ, provider, model):
    config = ai_config(environ)
    assert (config.provider if config else None, config.model if config else None) == (provider, model)


def test_the_prefixed_key_wins_and_never_reaches_a_log_line():
    config = ai_config({"PROSPEKTOR_ANTHROPIC_API_KEY": "sk-ant-mine", "ANTHROPIC_API_KEY": "sk-ant-other"})
    assert config.api_key == "sk-ant-mine" and "sk-ant" not in repr(config) and "sk-ant" not in str(config)


def test_make_client_builds_the_adapter_or_nothing():
    assert make_client({}) is None
    anthropic_client = make_client({"ANTHROPIC_API_KEY": "sk-ant", "PROSPEKTOR_AI_MODEL": "claude-sonnet-5-5"})
    assert (anthropic_client.provider, anthropic_client.model) == ("anthropic", "claude-sonnet-5-5")
    local = make_client({"PROSPEKTOR_AI_BASE_URL": "http://localhost:11434/v1/", "PROSPEKTOR_AI_MODEL": "qwen2.5"})
    assert (local.provider, local.model, local.base_url) == ("openai", "qwen2.5", "http://localhost:11434/v1")


# --- Anthropic -----------------------------------------------------------------------------------


def anthropic_client(handler, **options) -> AnthropicClient:
    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    sdk = anthropic.AsyncAnthropic(api_key="sk-ant-test", http_client=http, max_retries=0)
    return AnthropicClient(sdk, DEFAULT_MODEL, **options)


def message(text: str, stop: str = "end_turn", **usage) -> dict:
    counts = {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 0} | usage
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": DEFAULT_MODEL, "stop_reason": stop,
        "stop_sequence": None, "content": [{"type": "text", "text": text}], "usage": counts,
    }  # fmt: skip


def test_anthropic_caches_the_system_block_and_asks_for_the_schema():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=message('{"score": 70, "reason": "fits"}'))

    client = anthropic_client(handler, effort="low")
    answer, used = asyncio.run(client.complete_json("You score.", "Lead: Smile Dental", Answer, max_tokens=300))

    assert answer == Answer(score=70, reason="fits")
    assert used == Usage(requests=1, input_tokens=120, output_tokens=30, cache_read_tokens=900)
    [body] = seen
    assert body["system"] == [{"type": "text", "text": "You score.", "cache_control": {"type": "ephemeral"}}]
    assert body["max_tokens"] == 300 and body["messages"] == [{"role": "user", "content": "Lead: Smile Dental"}]
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"


def test_anthropic_plain_text_sends_no_output_config():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=message("Hello", stop="max_tokens"))

    result = asyncio.run(anthropic_client(handler).complete("s", "p", max_tokens=10))
    assert (result.text, result.stop) == ("Hello", "length") and "output_config" not in seen[0]


@pytest.mark.parametrize(
    "status, error", [(401, LLMRefused), (403, LLMRefused), (429, LLMTransient), (529, LLMTransient), (400, LLMError)]
)
def test_anthropic_errors_become_the_protocols_errors(status, error):
    def handler(request):
        return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "no"}})

    with pytest.raises(error):
        asyncio.run(anthropic_client(handler).complete("s", "p", max_tokens=10))


def test_a_truncated_json_answer_is_retried_once_then_invalid():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx2.Response(200, json=message('{"score": 7', stop="max_tokens"))

    with pytest.raises(InvalidOutput) as invalid:
        asyncio.run(anthropic_client(handler).complete_json("s", "p", Answer, max_tokens=10))
    assert len(calls) == 2 and invalid.value.usage.requests == 2


# --- OpenAI-compatible ---------------------------------------------------------------------------


def chat(text: str, finish: str = "stop", cached: int = 0) -> dict:
    usage = {"prompt_tokens": 500, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": cached}}
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}], "usage": usage}


def openai_client(handler, **options) -> OpenAICompatibleClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatibleClient("gpt-test", base_url="http://llm.test/v1/", http=http, **options)


def test_openai_posts_chat_completions_in_json_mode():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=chat('```json\n{"score": 55, "reason": "maybe"}\n```', cached=300))

    answer, used = asyncio.run(openai_client(handler, api_key="sk-test").complete_json("You score.", "Lead", Answer, max_tokens=200))

    assert answer == Answer(score=55, reason="maybe")
    assert used == Usage(requests=1, input_tokens=200, output_tokens=40, cache_read_tokens=300)
    [request] = seen
    body = json.loads(request.content)
    assert str(request.url) == "http://llm.test/v1/chat/completions" and request.headers["authorization"] == "Bearer sk-test"
    assert body["response_format"] == {"type": "json_object"} and body["max_tokens"] == 200
    assert body["messages"][0]["role"] == "system" and '"score"' in body["messages"][0]["content"]


def test_openai_with_no_key_sends_no_authorization():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=chat("hi"))

    asyncio.run(openai_client(handler).complete("s", "p", max_tokens=5))
    assert "authorization" not in seen[0].headers


def test_a_server_that_rejects_json_mode_or_max_tokens_is_asked_again_without_it():
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        if "max_tokens" in body:
            return httpx.Response(400, json={"error": {"message": "use max_completion_tokens instead"}})
        return httpx.Response(200, json=chat('{"score": 1, "reason": "r"}'))

    client = openai_client(handler)
    answer, _ = asyncio.run(client.complete_json("s", "p", Answer))
    assert answer.score == 1 and len(bodies) == 3
    # Remembered: the next call is sent in the shape the server took.
    asyncio.run(client.complete_json("s", "p", Answer))
    assert len(bodies) == 4 and "response_format" not in bodies[-1] and bodies[-1]["max_completion_tokens"] == 2048


@pytest.mark.parametrize("status, error", [(401, LLMRefused), (429, LLMTransient), (503, LLMTransient), (404, LLMError)])
def test_openai_errors_become_the_protocols_errors(status, error):
    with pytest.raises(error):
        asyncio.run(openai_client(lambda request: httpx.Response(status, text="no")).complete("s", "p", max_tokens=5))


def test_a_connection_that_fails_is_transient():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMTransient):
        asyncio.run(openai_client(handler).complete("s", "p", max_tokens=5))


# --- reading JSON and repairing ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('Sure! Here it is: {"a": {"b": [1, 2]}} Let me know.', {"a": {"b": [1, 2]}}),
        ('<think>{"draft": true}</think>\n{"a": 2}', {"a": 2}),
        ('Steps: [{"step": 1}, {"step": 2}] done', [{"step": 1}, {"step": 2}]),
        ("no json here", None),
        ('{"a": 1', None),
    ],
)
def test_json_is_found_in_prose_fences_and_thinking(text, expected):
    assert extract_json(text) == expected


def test_the_repair_retry_tells_the_model_what_was_wrong():
    client = FakeLLM(lambda system, prompt, nth: {"score": 500, "reason": "x"} if nth == 0 else {"score": 50, "reason": "x"})
    answer, used = asyncio.run(client.complete_json("s", "p", Answer))
    assert answer.score == 50 and used.requests == 2
    assert "could not be used" in client.calls[1]["prompt"] and "score" in client.calls[1]["prompt"]


def test_prices_know_the_default_model_and_take_overrides(monkeypatch):
    assert cost_usd("claude-haiku-4-5", 1_000_000, 0) == 1.0
    assert cost_usd("claude-haiku-4-5", 0, 0, cache_read_tokens=1_000_000) == pytest.approx(0.1)
    assert cost_usd("llama3.1", 1000, 1000) is None
    monkeypatch.setenv("PROSPEKTOR_AI_PRICES", '{"llama": [0, 0], "gpt-4o-mini": [0.15, 0.6]}')
    assert cost_usd("llama3.1", 1000, 1000) == 0 and cost_usd("gpt-4o-mini-2024", 1_000_000, 0) == pytest.approx(0.15)
