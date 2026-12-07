"""Whether a candidate is this business's own website. Pure; rules first.

A wrong website is worse than none: its emails would be attached to the lead. So a rule accepts
only a domain the business's own name spells, with its phone or its place beside it, and two such
candidates are no answer.
"""

import re
import unicodedata
from functools import cache

import phonenumbers
from pydantic import BaseModel

from prospektor.core.models import Lead
from prospektor.core.normalize import domain_of
from prospektor.resolution.keys import is_generic
from prospektor.websearch.provider import Candidate

MAX_ASKED = 5
MODEL_MIN_CONFIDENCE = 0.8
# Labels for what tied the site to the lead; ESTIMATES, not measured rates.
CONFIDENCE = {"phone": 0.95, "name": 0.85, "model": 0.7}
_MIN_PHONE_DIGITS = 7
_MIN_POSTCODE_CHARS = 5  # a four-digit postcode also reads as a year or a price
_DISTINCTIVE_CHARS = 3
_NOT_NAME_WORDS = frozenset({
    "the", "and", "of", "at", "by", "for", "in", "pty", "ltd", "llc", "inc", "co", "company", "limited",
    "gmbh", "sarl", "plc", "corp", "group",
})  # fmt: skip


class Decision(BaseModel, frozen=True):
    """A website, or why there is none, or the candidates only the model can judge (`ask`)."""

    url: str | None = None
    method: str | None = None  # phone | name | model
    confidence: float = 0.0
    reason: str | None = None  # why no website: ambiguous | no_candidate | model_declined | …
    ask: tuple[Candidate, ...] = ()


def words(text: str | None) -> list[str]:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", plain.replace("'", ""))


def name_words(name: str) -> list[str]:
    kept = [word for word in words(name) if word not in _NOT_NAME_WORDS and len(word) > 1]
    return kept or words(name)


def label_of(url: str) -> str:
    """The first label of the registered domain, without hyphens: what a business names its site."""
    return (domain_of(url) or "").split(".")[0].replace("-", "")


def _name_words_spelling(label: str, names: tuple[str, ...], places: tuple[str, ...]) -> int:
    """The most name words used in splitting `label` wholly into name and place words; -1 when it cannot be."""

    @cache
    def best(rest: str) -> int:
        if not rest:
            return 0
        top = -1
        for word, worth in [(word, 1) for word in names] + [(word, 0) for word in places]:
            if rest.startswith(word) and (after := best(rest[len(word) :])) >= 0:
                top = max(top, after + worth)
        return top

    return best(label)


def named(lead: Lead, candidate: Candidate) -> bool:
    """The domain is spelled by the business's own name: two of its words, or its only one."""
    names = tuple(dict.fromkeys(name_words(lead.name)))
    label = label_of(candidate.url)
    if not names or not label:
        return False
    return _name_words_spelling(label, names, tuple(words(lead.locality))) >= min(2, len(names))


def _shown(candidate: Candidate) -> str:
    return f"{candidate.title} {candidate.snippet}"


def shows_phone(lead: Lead, candidate: Candidate) -> bool:
    digits = re.sub(r"\D", "", _shown(candidate))
    for phone in lead.phones:
        try:
            national = str(phonenumbers.parse(phone.value, lead.country).national_number)
        except phonenumbers.NumberParseException:
            continue
        if len(national) >= _MIN_PHONE_DIGITS and national in digits:
            return True
    return False


def shows_place(lead: Lead, candidate: Candidate) -> bool:
    # "Sydney's family dentist" shows Sydney.
    shown = " ".join(words(re.sub(r"['’]s\b", "", _shown(candidate))))
    locality = " ".join(words(lead.locality))
    if locality and f" {locality} " in f" {shown} ":
        return True
    postcode = "".join(words(lead.postcode))
    return len(postcode) >= _MIN_POSTCODE_CHARS and postcode in shown.replace(" ", "")


def distinctive_words(lead: Lead) -> list[str]:
    """The name's words that are not a category word or the place: what a directory's domain would not carry."""
    place = set(words(lead.locality))
    return [
        word for word in name_words(lead.name)
        if len(word) >= _DISTINCTIVE_CHARS and word not in place and not is_generic(word)
    ]  # fmt: skip


def plausible(lead: Lead, candidate: Candidate) -> bool:
    label = label_of(candidate.url)
    return any(word in label for word in distinctive_words(lead))


def _accepted(candidate: Candidate, method: str) -> Decision:
    return Decision(url=candidate.url, method=method, confidence=CONFIDENCE[method])


def decide(lead: Lead, sites: list[Candidate]) -> Decision:
    """`sites` are already filtered (`business_sites`). The rules' answer, or whom to ask the model about."""
    by_name = [site for site in sites if named(lead, site)]
    for method, evidence in (("phone", shows_phone), ("name", shows_place)):
        tied = [site for site in by_name if evidence(lead, site)]
        if len(tied) == 1:
            return _accepted(tied[0], method)
        if tied:
            return Decision(reason="ambiguous")
    asked = tuple(site for site in sites if plausible(lead, site))[:MAX_ASKED]
    return Decision(ask=asked) if asked else Decision(reason="no_candidate")


def accept_pick(asked: tuple[Candidate, ...], choice: int, confidence: float) -> Decision:
    """The model's pick as a decision. `choice` is 1-based; 0, out of range or unsure is no website."""
    if not 1 <= choice <= len(asked) or confidence < MODEL_MIN_CONFIDENCE:
        return Decision(reason="model_declined")
    return _accepted(asked[choice - 1], "model")
