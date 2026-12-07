"""Resume tokens for live discovery: opaque to the caller, never a secret."""

import base64
import json
from typing import Any

from prospektor.sources.errors import SourceError

# A token is stored with the staged records, so nothing that opens an account may be put in it.
_FORBIDDEN = ("key", "token", "secret", "password", "credential", "authorization")


def encode_token(state: dict[str, Any]) -> str:
    for name in state:
        if any(word in name.lower() for word in _FORBIDDEN):
            raise ValueError(f"a resume token must not carry a credential: {name!r}")
    body = json.dumps(state, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(body.encode()).decode()


def decode_token(token: str) -> dict[str, Any]:
    try:
        state = json.loads(base64.urlsafe_b64decode(token.encode()))
    except ValueError as error:
        raise SourceError("unreadable resume token", retry=False) from error
    if not isinstance(state, dict):
        raise SourceError("unreadable resume token", retry=False)
    return state
