"""NeverBounce's single check (API v4.2) as a `Verifier`.

    GET https://api.neverbounce.com/v4.2/single/check?key=KEY&email=ADDRESS&timeout=SECONDS

Built from NeverBounce's developer pages, read 2026-12-07, and never run against NeverBounce. Every
answer is HTTP 200: a failure is a `status` other than `success`.
"""

from decimal import Decimal

import httpx

from prospektor.verify.http import get_json
from prospektor.verify.provider import VerifierError, VerifierRejected

NAME = "neverbounce"
KEY_ENV = "PROSPEKTOR_NEVERBOUNCE_API_KEY"
URL = "https://api.neverbounce.com/v4.2/single/check"
_PROVIDER_TIMEOUT = 15
# UNVERIFIED: pay as you go at $8 per 1,000, from a third party quoting https://neverbounce.com/pricing.
USD_PER_1000 = Decimal("8")
_RESULTS = {"valid": "ok", "invalid": "invalid", "disposable": "disposable", "catchall": "catch_all", "unknown": "unknown"}
_REFUSED = frozenset({"auth_failure", "bad_referrer"})
_BUSY = frozenset({"throttle_triggered", "temp_unavail"})
# UNVERIFIED: no out-of-credits status is documented; it is taken to arrive as `general_failure` naming credits.
_NO_CREDITS = "credit"


class NeverBounce:
    name = NAME
    key_env = KEY_ENV
    usd_per_1000 = USD_PER_1000

    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None):
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=_PROVIDER_TIMEOUT + 5)

    async def verify(self, email: str) -> str:
        params = {"key": self._key, "email": email, "timeout": _PROVIDER_TIMEOUT}
        _, body = await get_json(self._client, URL, params)
        status = str(body.get("status") or "")
        message = str(body.get("message") or status)[:120]
        if status in _REFUSED or (status == "general_failure" and _NO_CREDITS in message.lower()):
            raise VerifierRejected(message)
        if status in _BUSY:
            raise VerifierError(message, retry=True)
        if status != "success":
            raise VerifierError(message)
        result = body.get("result")
        if result not in _RESULTS:
            raise VerifierError(f"unexpected result {str(result)[:40]!r}")
        return _RESULTS[result]

    async def aclose(self) -> None:
        await self._client.aclose()
