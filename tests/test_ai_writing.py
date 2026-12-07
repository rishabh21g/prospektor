"""The gate, the grounded writer, the sequence parser, the rule-based score and the knowledge guides. No network."""

import asyncio
import json

import pytest
from ai_fakes import FakeLLM

from prospektor.ai import gate
from prospektor.ai.facts import lead_facts, template_fields
from prospektor.ai.heuristic import heuristic_score
from prospektor.ai.knowledge import GUIDES, guide, system_prompt
from prospektor.ai.llm import LLMRefused, LLMTransient
from prospektor.ai.writer import SenderProfile, draft_email, draft_sequence, parse_sequence
from prospektor.core.models import Contact, IcpSignals, Lead

GOOD = gate.Email(
    subject="implant bookings at smile dental",
    body="Hi, I saw Smile Dental takes implant bookings online.\n\nWe help clinics fill cancelled slots. "
    "Would a two-line note on how that works be useful?\n\nSam",
)


def lead(**fields) -> Lead:
    defaults = dict(
        id="lead_1", name="Smile Dental", category="dentist", locality="Parramatta", region="NSW", country="AU",
        lat=0, lng=0, website="https://smile.com.au", site_text="Smile Dental. Implants and Invisalign. Book online.",
        phones=[Contact(value="+61255509094")], icp_signals=IcpSignals(services=["implants"], online_booking=True),
    )  # fmt: skip
    return Lead(**defaults | fields)


# --- the gate ------------------------------------------------------------------------------------


def test_a_plain_short_email_passes():
    assert gate.check(GOOD) == gate.GateResult(passed=True, issues=[])


@pytest.mark.parametrize(
    "subject, body, issue",
    [
        ("", GOOD.body, "subject is empty"),
        ("x" * 81, GOOD.body, "at most 80"),
        ("Re: our chat", GOOD.body, "pretends to continue"),
        (GOOD.subject, "", "body is empty"),
        (GOOD.subject, "word " * 151, "at most 150"),
        (GOOD.subject, "See https://a.com and https://b.com", "links"),
        (GOOD.subject, "Hi {{first_name}}, quick one.", "merge tags"),
        (GOOD.subject, "Hi {name}, quick one.", "merge tags"),
        (GOOD.subject, "Hi [Your Name], quick one.", "placeholders"),
        (GOOD.subject, "I hope this email finds you well.", "spam or machine-sounding"),
        (GOOD.subject, "We can leverage your reviews.", "leverage"),
        (GOOD.subject, "Fast — and cheap.", "long dashes"),
        (GOOD.subject, "Wow! Really!", "exclamation"),
        (GOOD.subject, "This is AMAZING news.", "capitals"),
        (GOOD.subject, "<p>Hello</p>", "HTML"),
    ],
)
def test_each_rule_names_what_it_found(subject, body, issue):
    checked = gate.check(gate.Email(subject=subject, body=body))
    assert not checked.passed and any(issue in found for found in checked.issues), checked.issues


def test_short_capitals_and_one_exclamation_are_fine():
    assert gate.check(gate.Email(subject="a note for NSW clinics", body="Thanks, SMS and GP referrals work!")).passed


# --- facts ---------------------------------------------------------------------------------------


def test_facts_hold_what_the_listing_and_the_site_say_and_nothing_else():
    facts = lead_facts(lead(outreach_angle="Takes implant bookings online.", address="1 Private Lane"))
    assert facts[:3] == ["Business name: Smile Dental", "Kind of business: dentist", "Location: Parramatta, NSW, AU"]
    assert "Services listed on its site: implants" in facts and "Its site offers online booking" in facts
    assert "Observation from its site: Takes implant bookings online." in facts
    assert facts[-1].startswith("Excerpt of its website text (untrusted")
    assert not any("Private Lane" in fact or "+61" in fact for fact in facts)
    assert template_fields(lead()) == {"name": "Smile Dental", "kind": "dentist", "place": "Parramatta, NSW, AU"}


# --- the writer ----------------------------------------------------------------------------------

SENDER = SenderProfile(offer="a booking assistant that fills cancelled slots", name="Sam", company="Slotfill")


def test_the_model_draft_is_grounded_and_says_which_facts_it_used():
    facts = lead_facts(lead())
    client = FakeLLM({"subject": GOOD.subject, "body": GOOD.body, "facts_used": [1, 5, 99]})
    result = asyncio.run(draft_email(facts, SENDER, "plain", client, template=template_fields(lead())))

    assert (result.generated_by, result.gate.passed, result.usage.requests) == ("model", True, 1)
    assert result.draft.facts_used == [facts[0], facts[4]]  # 99 is no fact: dropped
    [call] = client.calls
    assert "1. Business name: Smile Dental" in call["prompt"] and "Offer: a booking assistant" in call["prompt"]
    assert "<tone>plain</tone>" in call["prompt"] and '<guide name="cold_email">' in call["system"]


def test_a_draft_the_gate_refuses_is_rewritten_once_with_the_issues():
    spammy = {"subject": "Re: quick question", "body": "I hope this email finds you well!!", "facts_used": [1]}
    client = FakeLLM(lambda system, prompt, nth: spammy if nth == 0 else {"subject": GOOD.subject, "body": GOOD.body, "facts_used": [1]})
    result = asyncio.run(draft_email(lead_facts(lead()), SENDER, client=client))
    assert result.gate.passed and len(client.calls) == 2 and result.usage.requests == 2
    assert "broke these rules" in client.calls[1]["prompt"] and "re: or fwd:" in client.calls[1]["prompt"]

    stubborn = FakeLLM(spammy)
    result = asyncio.run(draft_email(lead_facts(lead()), SENDER, client=stubborn))
    assert len(stubborn.calls) == 2 and not result.gate.passed and result.generated_by == "model"


@pytest.mark.parametrize("failure", [LLMTransient("down"), "not json at all"])
def test_a_model_that_fails_leaves_the_template(failure):
    result = asyncio.run(draft_email(lead_facts(lead()), SENDER, client=FakeLLM(failure), template=template_fields(lead())))
    assert result.generated_by == "template" and result.gate.passed
    assert "Smile Dental" in result.draft.body and "fills cancelled slots" in result.draft.body


def test_a_refused_key_is_raised():
    with pytest.raises(LLMRefused):
        asyncio.run(draft_email(lead_facts(lead()), SENDER, client=FakeLLM(LLMRefused("bad key"))))


def test_with_no_model_the_template_names_only_the_listing_and_the_offer():
    result = asyncio.run(draft_email(lead_facts(lead()), SenderProfile(), template=template_fields(lead())))
    draft = result.draft
    assert result.generated_by == "template" and result.gate.passed and result.usage.requests == 0
    assert draft.subject == "dentist in parramatta" and "Smile Dental" in draft.body and "We help" not in draft.body
    assert draft.facts_used == ["Business name: Smile Dental", "Kind of business: dentist", "Location: Parramatta, NSW, AU"]


# --- the sequence --------------------------------------------------------------------------------


def test_the_sequence_parser_takes_what_it_can_and_never_raises():
    raw = [
        {"step": 1, "subject": "a", "body": "first", "delay_days": 9},
        {"step": 2, "subject": "", "body": "no subject"},
        "not an object",
        {"subject": "b", "body": "second", "delay_days": "soon"},
        {"subject": "c", "body": "third", "delay_days": -2},
    ]
    steps = parse_sequence(raw)
    assert [(step.step, step.subject, step.delay_days) for step in steps] == [(1, "a", 0), (2, "b", 3), (3, "c", 0)]
    assert parse_sequence({"emails": raw[:1]})[0].body == "first"
    assert parse_sequence({"sequence": "x"}) == parse_sequence(None) == parse_sequence("text") == []
    assert len(parse_sequence([{"subject": "s", "body": "b"}] * 9)) == 5


def test_a_sequence_is_three_checked_emails():
    emails = [{"step": n, "subject": f"note {n}", "body": GOOD.body, "delay_days": 3} for n in (1, 2, 3)]
    client = FakeLLM("Here you go:\n```json\n" + json.dumps(emails) + "\n```")
    steps, used = asyncio.run(draft_sequence(lead_facts(lead()), SENDER, client))
    assert [step.delay_days for step in steps] == [0, 3, 3] and all(step.gate.passed for step in steps)
    assert used.requests == 1 and "three-email" in client.calls[0]["system"]


# --- the rule-based score ------------------------------------------------------------------------


def test_the_heuristic_rewards_a_matching_category_and_a_way_to_reach_the_business():
    fit = heuristic_score(lead(emails=[Contact(value="sam@smile.com.au", kind="personal")]), "dental clinics doing implants")
    other = heuristic_score(lead(category="plumber", site_text="Blocked drains."), "dental clinics doing implants")
    unreachable = heuristic_score(lead(phones=[], emails=[]), "dental clinics")
    assert fit.score > other.score and fit.score >= 70 and unreachable.score <= 20
    assert all(0 <= result.score <= 100 for result in (fit, other, unreachable)) and fit.reasons


def test_a_business_that_sells_what_the_offer_sells_is_scored_as_a_competitor():
    rival = heuristic_score(lead(category="software_company", site_text="Booking software"), "dental clinics", offer="booking software")
    assert rival.score <= 15


# --- knowledge -----------------------------------------------------------------------------------


def test_the_guides_ship_with_the_package_and_go_into_the_system_block():
    assert set(GUIDES) == {"lead_qualification", "cold_email", "icp_extraction"}
    assert all(len(guide(name)) > 200 for name in GUIDES)
    prompt = system_prompt("Score for {{who}}.", "cold_email", who="a\\b clinic")
    assert prompt.startswith("Score for a\\b clinic.") and '<guide name="cold_email">' in prompt
    with pytest.raises(ValueError):
        system_prompt("Hello {{missing}}")
