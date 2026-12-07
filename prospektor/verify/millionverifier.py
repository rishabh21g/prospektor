"""MillionVerifier single-email API.

    GET https://api.millionverifier.com/api/v3/?api=KEY&email=ADDRESS&timeout=SECONDS

Contract from https://developer.millionverifier.com/ and
https://help.millionverifier.com/email-verification-api/real-time-api (read 2026-10-03):
the JSON answer carries `result` (ok, catch_all, unknown, error, disposable, invalid; `resultcode` 1-6),
and an `error` string, empty on success. The rate limit is 160 requests per second. Each call costs
one credit, repeats of the same address included, except that "risky" results are not charged.
"""

from decimal import Decimal

import httpx

from prospektor.verify.provider import VerifierError, VerifierRejected

URL = "https://api.millionverifier.com/api/v3/"
KEY_ENV = "PROSPEKTOR_MILLIONVERIFIER_API_KEY"  # MILLIONVERIFIER_API_KEY is read too
# 50,000 credits for $89 (https://www.millionverifier.com/#pricing, read 2026-12-07).
USD_PER_1000 = Decimal("1.78")
# Seconds MillionVerifier may spend on one address (it accepts 2-60); ours is a little longer.
_PROVIDER_TIMEOUT = 15
_RESULTS = {"ok", "catch_all", "invalid", "disposable", "unknown"}
# The docs name these failures (no key, invalid key, insufficient credits, blocked IP) but not their
# exact wording, so they are matched loosely.
_ACCOUNT_ERRORS = ("apikey", "api key", "credit", "ip address", "blocked")


class MillionVerifier:
    name = "millionverifier"
    key_env = KEY_ENV
    usd_per_1000 = USD_PER_1000

    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None):
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=_PROVIDER_TIMEOUT + 5)

    async def verify(self, email: str) -> str:
        params = {"api": self._key, "email": email, "timeout": _PROVIDER_TIMEOUT}
        # Errors are re-raised without the request URL, which holds the key.
        try:
            response = await self._client.get(URL, params=params)
        except httpx.HTTPError as error:
            raise VerifierError(type(error).__name__, retry=True) from None
        if response.status_code == 429 or response.status_code >= 500:
            raise VerifierError(f"HTTP {response.status_code}", retry=True)
        if response.status_code in (401, 403):
            raise VerifierRejected(f"HTTP {response.status_code}")
        try:
            answer = response.json()
            message, result = str(answer.get("error") or ""), answer.get("result")
        except (ValueError, AttributeError):
            raise VerifierError(f"HTTP {response.status_code}, not JSON") from None
        if message:
            if any(word in message.lower() for word in _ACCOUNT_ERRORS):
                raise VerifierRejected(message)
            raise VerifierError(message, retry=True)
        if result == "error":
            raise VerifierError("the verifier could not check this address", retry=True)
        if result not in _RESULTS:
            raise VerifierError(f"unexpected result {result!r}")
        return result

    async def aclose(self) -> None:
        await self._client.aclose()

