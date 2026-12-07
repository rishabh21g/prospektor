"""ZeroBounce's single-address validation (API v2) as a `Verifier`.

    GET https://api.zerobounce.net/v2/validate?api_key=KEY&email=ADDRESS&timeout=SECONDS

Built from ZeroBounce's public pages, read 2026-12-07, and never run against ZeroBounce. An `unknown`
answer is not charged. A bad key and an empty balance share one `error` text, so both are a refusal.
"""

from decimal import Decimal

import httpx

from prospektor.verify.http import get_json
from prospektor.verify.provider import VerifierError, VerifierRejected

NAME = "zerobounce"
KEY_ENV = "PROSPEKTOR_ZEROBOUNCE_API_KEY"
URL = "https://api.zerobounce.net/v2/validate"
# Seconds ZeroBounce may spend on one address (it accepts 3-60); a slow server then reads as unknown.
_PROVIDER_TIMEOUT = 15
# Pay as you go, 100,000 credits for $649 (https://www.zerobounce.net/email-validation-pricing).
USD_PER_1000 = Decimal("6.49")
_REFUSALS = ("api key", "credits")

# status -> ours; `valid` and `do_not_mail` are refined by their sub_status below.
_STATUSES = {
    "valid": "ok", "catch-all": "catch_all", "invalid": "invalid", "unknown": "unknown",
    "spamtrap": "invalid", "abuse": "invalid", "do_not_mail": "invalid",
}  # fmt: skip
_SUB_STATUSES = {
    "disposable": "disposable", "mx_forward": "disposable",
    # A shared inbox (info@) is exactly what a local business is reached at.
    "role_based": "ok", "role_based_catch_all": "catch_all", "role_based_accept_all": "catch_all",
}  # fmt: skip


def status_of(body: dict) -> str:
    """Ours for one answer. Raises VerifierError for a status ZeroBounce does not document."""
    status, sub = str(body.get("status") or ""), str(body.get("sub_status") or "")
    if status not in _STATUSES:
        raise VerifierError(f"unexpected status {status[:40]!r}")
    if status in ("valid", "do_not_mail") and sub in _SUB_STATUSES:
        return _SUB_STATUSES[sub]
    return _STATUSES[status]


class ZeroBounce:
    name = NAME
    key_env = KEY_ENV
    usd_per_1000 = USD_PER_1000

    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None):
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=_PROVIDER_TIMEOUT + 5)

    async def verify(self, email: str) -> str:
        params = {"api_key": self._key, "email": email, "ip_address": "", "timeout": _PROVIDER_TIMEOUT}
        status, body = await get_json(self._client, URL, params)
        if message := str(body.get("error") or ""):
            if any(word in message.lower() for word in _REFUSALS):
                raise VerifierRejected(message[:120])
            raise VerifierError(message[:120], retry=True)
        if status in (401, 403):
            raise VerifierRejected(f"HTTP {status}")
        if status != 200:
            raise VerifierError(f"HTTP {status}")
        return status_of(body)

    async def aclose(self) -> None:
        await self._client.aclose()
