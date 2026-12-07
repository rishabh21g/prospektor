import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from prospektor.ai.anthropic_client import AnthropicClient
from prospektor.ai.client import DEFAULT_MODEL, cost_usd, make_client
from prospektor.ai.cost import estimate_cost
from prospektor.ai.icp import HEURISTIC_LABEL, score_leads
from prospektor.ai.llm import LLMRefused
from prospektor.ai.outreach import suggest_outreach
from prospektor.core.models import Contact, IcpSignals, Lead

SIGNALS = {"services": ["implants"], "online_booking": True, "multi_location": None, "size": None, "other": []}
GOOD_SCORE = {"score": 82, "reasons": ["offers implants"], "signals": SIGNALS, "note": "Takes implant bookings online."}
GOOD_OUTREACH = {"angle": "Online booking already in place", "opener": "You take bookings online. So do we."}
ICP = "Private dental clinics that offer implants and take online bookings."


def lead(id="1", **fields):
    defaults = dict(name=f"Clinic {id}", lat=0, lng=0, site_text=f"Clinic {id}: implants, book online.",
                    phones=[Contact(value="+61255509094")])  # fmt: skip
    return Lead(id=id, **{**defaults, **fields})


class FakeSDK:
    """Stands in for AsyncAnthropic at the SDK boundary. reply(prompt, nth call overall) -> dict, str or Exception."""

    def __init__(self, reply):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self._reply = reply

    async def _create(self, **request):
        prompt = request["messages"][0]["content"]
        self.calls.append(request)
        reply = self._reply(prompt, len(self.calls) - 1)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=None),
        )


def fake_client(reply) -> tuple[AnthropicClient, FakeSDK]:
    sdk = FakeSDK(reply)
    return AnthropicClient(sdk, DEFAULT_MODEL), sdk  # type: ignore[arg-type]


class FakeClient(AnthropicClient):
    """The Anthropic adapter over FakeSDK, for tests that read the SDK requests (`calls`) and swap `_reply`."""

    def __init__(self, reply):
        super().__init__(FakeSDK(reply), DEFAULT_MODEL)  # type: ignore[arg-type]

    @property
    def calls(self) -> list[dict]:
        return self.sdk.calls

    @property
    def _reply(self):
        return self.sdk._reply

    @_reply.setter
    def _reply(self, reply) -> None:
        self.sdk._reply = reply


def api_error(status):
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    kind = {401: anthropic.AuthenticationError, 500: anthropic.InternalServerError}[status]
    return kind("boom", response=response, body=None)


def score(leads, reply, **options):
    client, sdk = fake_client(reply)
    scored, usage = asyncio.run(score_leads(leads, ICP, client=client, **options))
    return scored, usage, sdk


def test_valid_output_lands_on_the_lead_with_usage():
    scored, usage, sdk = score([lead()], lambda prompt, nth: GOOD_SCORE, offer="Booking software")
    assert scored[0].icp_score == 82 and scored[0].icp_reasons == ["offers implants"]
    assert scored[0].icp_signals == IcpSignals(services=["implants"], online_booking=True)
    assert scored[0].outreach_angle == "Takes implant bookings online."
    assert (usage.done, usage.requests, usage.input_tokens, usage.output_tokens) == (1, 1, 1000, 200)
    assert (usage.provider, usage.model) == ("anthropic", DEFAULT_MODEL)
    assert usage.cost_usd == pytest.approx(0.002)
    request = sdk.calls[0]
    assert request["model"] == DEFAULT_MODEL
    prompt = request["messages"][0]["content"]
    assert ICP in prompt and "book online" in prompt and "<offer>\nBooking software" in prompt
    # The task's instructions and its guide are one cached block.
    [system] = request["system"]
    assert system["cache_control"] == {"type": "ephemeral"} and '<guide name="lead_qualification">' in system["text"]
    schema = request["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False and "maximum" not in schema["properties"]["score"]


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD_SCORE, "score": 140},
        {**GOOD_SCORE, "score": "high"},
        {**GOOD_SCORE, "reasons": []},
        {"score": 50, "reasons": ["x"]},
        {**GOOD_SCORE, "signals": {**SIGNALS, "online_booking": "maybe"}},
        "not json",
    ],
)
def test_invalid_output_is_repaired_once_then_the_lead_gets_the_heuristic_score(bad):
    scored, usage, sdk = score([lead()], lambda prompt, nth: bad)
    assert len(sdk.calls) == 2 and "could not be used" in sdk.calls[1]["messages"][0]["content"]
    assert scored[0].icp_score is not None and scored[0].icp_reasons[0] == HEURISTIC_LABEL
    assert (usage.done, usage.heuristic, usage.requests) == (0, 1, 2) and "1" in usage.failed


def test_the_repair_attempt_recovers_from_one_invalid_answer():
    scored, usage, sdk = score([lead()], lambda prompt, nth: GOOD_SCORE if nth else {**GOOD_SCORE, "score": -5})
    assert scored[0].icp_score == 82 and len(sdk.calls) == 2 and not usage.failed


def test_answers_in_a_code_fence_or_with_prose_are_read():
    fenced = "Here you go:\n```json\n" + json.dumps(GOOD_SCORE) + "\n```\nHope that helps."
    scored, _, sdk = score([lead()], lambda prompt, nth: fenced)
    assert scored[0].icp_score == 82 and len(sdk.calls) == 1


def test_one_failed_lead_does_not_fail_the_batch():
    def reply(prompt, nth):
        if "Clinic 2" in prompt:
            return api_error(500)
        return "garbage" if "Clinic 3" in prompt else GOOD_SCORE

    scored, usage, _ = score([lead("1"), lead("2"), lead("3"), lead("4")], reply, concurrency=2)
    assert [item.icp_score for item in scored][::3] == [82, 82]
    assert [item.icp_reasons[0] for item in scored[1:3]] == [HEURISTIC_LABEL, HEURISTIC_LABEL]
    assert set(usage.failed) == {"2", "3"} and (usage.done, usage.heuristic) == (2, 2)
    assert "LLMTransient" in usage.failed["2"]


def test_a_worker_leaves_a_rate_limited_lead_unscored_for_its_retry():
    scored, usage, _ = score([lead()], lambda prompt, nth: api_error(500), transient_fallback=False)
    assert scored[0].icp_score is None and usage.heuristic == 0 and "1" in usage.failed


def test_a_rejected_key_stops_the_batch():
    with pytest.raises(LLMRefused):
        score([lead()], lambda prompt, nth: api_error(401))


def test_only_leads_with_site_text_and_a_contact_are_scored():
    leads = [
        lead("1"),
        lead("2", site_text=None),
        lead("3", site_text=""),
        lead("4", phones=[]),
        lead("5", phones=[], emails=[Contact(value="info@smile.com.au")]),
    ]
    scored, usage, sdk = score(leads, lambda prompt, nth: GOOD_SCORE)
    assert [item.icp_score for item in scored] == [82, None, None, None, 82]
    assert (usage.done, usage.skipped, len(sdk.calls)) == (2, 3, 2)


def test_with_no_model_every_scorable_lead_gets_the_heuristic_score_and_no_opener():
    leads = [lead("1"), lead("2", site_text=None)]
    scored, usage = asyncio.run(score_leads(leads, ICP, client=None))
    assert scored[0].icp_reasons[0] == HEURISTIC_LABEL and 0 <= scored[0].icp_score <= 100
    assert scored[1].icp_score is None and (usage.heuristic, usage.skipped, usage.requests, usage.cost_usd) == (1, 1, 0, 0.0)
    drafted, usage = asyncio.run(suggest_outreach([lead(icp_score=90)], ICP, client=None))
    assert drafted[0].outreach_opener is None and usage.skipped == 1


def test_outreach_only_for_leads_at_or_above_the_threshold():
    leads = [lead("1", icp_score=60), lead("2", icp_score=59), lead("3"), lead("4", icp_score=95)]
    client, sdk = fake_client(lambda prompt, nth: GOOD_OUTREACH)
    drafted, usage = asyncio.run(suggest_outreach(leads, ICP, offer="Booking software", tone="blunt", client=client))
    assert [bool(item.outreach_opener) for item in drafted] == [True, False, False, True]
    assert drafted[0].outreach_angle == GOOD_OUTREACH["angle"] and usage.skipped == 2
    prompt = sdk.calls[0]["messages"][0]["content"]
    assert "<tone>blunt</tone>" in prompt and "Booking software" in prompt
    assert '<guide name="cold_email">' in sdk.calls[0]["system"][0]["text"]

    client, _ = fake_client(lambda prompt, nth: GOOD_OUTREACH)
    drafted, _ = asyncio.run(suggest_outreach(leads, ICP, threshold=90, client=client))
    assert [bool(item.outreach_opener) for item in drafted] == [False, False, False, True]


def test_outreach_sees_only_the_signals_and_site_text():
    known = lead(icp_score=80, icp_signals=IcpSignals(services=["implants"]), address="1 Secret St", postcode="2150")
    client, sdk = fake_client(lambda prompt, nth: GOOD_OUTREACH)
    asyncio.run(suggest_outreach([known], ICP, client=client))
    prompt = sdk.calls[0]["messages"][0]["content"]
    assert '"services":["implants"]' in prompt and known.site_text in prompt
    assert "Secret St" not in prompt and "+61255509094" not in prompt


def test_multi_line_angle_is_invalid_and_isolated():
    bad = {**GOOD_OUTREACH, "angle": "line one\nline two"}
    client, sdk = fake_client(lambda prompt, nth: bad)
    drafted, usage = asyncio.run(suggest_outreach([lead(icp_score=80)], ICP, client=client))
    assert drafted[0].outreach_angle is None and len(sdk.calls) == 2 and "1" in usage.failed


def test_no_key_means_no_client_rather_than_an_error():
    assert make_client({}) is None


def test_cost_estimate_counts_only_scorable_leads():
    leads = [lead(str(n), site_text="x" * 4000) for n in range(10)] + [lead("no-text", site_text=None)]
    estimate = estimate_cost(leads, ICP)
    assert (estimate.to_score, estimate.to_draft) == (10, 3)
    assert estimate.input_tokens > 10 * 1000 and 0.01 < estimate.usd < 0.1
    assert estimate_cost(leads, ICP, outreach=False).usd < estimate.usd
    assert cost_usd("claude-haiku-4-5", 1_000_000, 1_000_000) == 6.0
    assert cost_usd("some-other-model", 1, 1) is None
    assert estimate_cost(leads, ICP, model="llama3.1:8b").usd is None
