"""Find the JSON in a model's answer: bare, in a code fence, or wrapped in prose. Pure."""

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)
_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL)  # what some local reasoning models print first


def extract_json(text: str) -> Any | None:
    """The first object or array that parses, or None. Prefers the whole answer, then a fenced block,
    then the span from the first opening bracket to its last closing one."""
    cleaned = _THINKING.sub("", text or "").strip()
    for candidate in (cleaned, *(block.strip() for block in _FENCE.findall(cleaned))):
        if (found := _loads(candidate)) is not None:
            return found
    spans = []
    for opening, closing in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(opening), cleaned.rfind(closing)
        if start != -1 and end > start:
            spans.append((start, cleaned[start : end + 1]))
    for _, span in sorted(spans):
        if (found := _loads(span)) is not None:
            return found
    return None


def _loads(text: str) -> Any | None:
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
