"""The deterministic check every drafted email passes before anyone sees it as ready. Pure.

Prompts ask for these rules; this enforces them, because a model can ignore a prompt.
"""

import re

from pydantic import BaseModel

# Spam-filter triggers and phrases that read as machine-written. Matched case-insensitively.
BANNED_PHRASES = (
    "act now", "buy now", "click here", "click below", "limited time", "limited offer", "exclusive deal",
    "special offer", "risk-free", "risk free", "no obligation", "no pressure", "100% free", "make money",
    "double your", "guaranteed", "congratulations", "don't miss",
    "hope this finds you", "hope this email finds you", "hope you're doing well", "hope you are doing well",
    "just following up", "just wanted to", "reaching out because", "i'd love to", "picture this",
    "imagine if", "what if i told you", "in today's fast-paced", "game-changer", "game changer",
    "revolutionize", "revolutionise", "cutting-edge", "cutting edge", "unlock your", "supercharge",
    "elevate your", "seamless", "leverage", "delve", "synergy", "navigate the landscape",
    "worth a quick chat", "worth a quick call", "as an ai", "as a language model",
)  # fmt: skip
MAX_WORDS = 150
MAX_LINKS = 1
MAX_SUBJECT_CHARS = 80

_MERGE_TAG = re.compile(r"\{\{[^{}]*\}\}|\{\s*\w+\s*\}")
_PLACEHOLDER = re.compile(r"\[(?:your|insert|first|last|company|business|name|sender|recipient)[^\]]*\]", re.IGNORECASE)
_LINK = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_HTML = re.compile(r"<\s*/?\s*(?:html|body|div|p|br|table|img|a|span|b|strong|i|em)\b", re.IGNORECASE)
_SHOUTING = re.compile(r"\b[A-Z]{5,}\b")
_FAKE_THREAD = re.compile(r"^\s*(?:re|fwd?)\s*:", re.IGNORECASE)


class GateResult(BaseModel):
    passed: bool
    issues: list[str] = []


class Email(BaseModel):
    subject: str
    body: str


def check(draft: Email, *, max_words: int = MAX_WORDS, max_links: int = MAX_LINKS) -> GateResult:
    """Every rule the draft breaks, in a sentence each; `passed` only when there are none."""
    subject, body = (draft.subject or "").strip(), (draft.body or "").strip()
    issues: list[str] = []
    if not subject:
        issues.append("the subject is empty")
    elif len(subject) > MAX_SUBJECT_CHARS:
        issues.append(f"the subject is {len(subject)} characters; at most {MAX_SUBJECT_CHARS}")
    if _FAKE_THREAD.match(subject):
        issues.append("the subject pretends to continue a thread (re: or fwd:)")
    if not body:
        issues.append("the body is empty")
    if (words := len(body.split())) > max_words:
        issues.append(f"the body has {words} words; at most {max_words}")
    if (links := len(_LINK.findall(body))) > max_links:
        issues.append(f"the body has {links} links; at most {max_links}")
    text = f"{subject}\n{body}"
    if tags := sorted(set(_MERGE_TAG.findall(text))):
        issues.append(f"unfilled merge tags: {', '.join(tags[:3])}")
    if holes := sorted(set(_PLACEHOLDER.findall(text))):
        issues.append(f"unfilled placeholders: {', '.join(holes[:3])}")
    lowered = text.lower().replace("\u2019", "'")
    if hits := [phrase for phrase in BANNED_PHRASES if phrase in lowered]:
        issues.append(f"spam or machine-sounding phrases: {', '.join(hits[:3])}")
    if "—" in text:
        issues.append("long dashes (—) read as machine-written")
    if text.count("!") > 1:
        issues.append("more than one exclamation mark")
    if shouting := _SHOUTING.findall(text):
        issues.append(f"words in capitals: {', '.join(shouting[:3])}")
    if _HTML.search(body):
        issues.append("HTML markup; plain text only")
    return GateResult(passed=not issues, issues=issues)
