"""One GET to a verifier's API, with what went wrong said as a `VerifierError`."""

from typing import Any

import httpx

from prospektor.verify.provider import VerifierError


async def get_json(client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """The status and the JSON object of the answer. No message carries the URL: the key is in it."""
    try:
        response = await client.get(url, params=params)
    except httpx.HTTPError as error:
        raise VerifierError(type(error).__name__, retry=True) from None
    if response.status_code == 429 or response.status_code >= 500:
        raise VerifierError(f"HTTP {response.status_code}", retry=True)
    try:
        body = response.json()
    except ValueError:
        raise VerifierError(f"HTTP {response.status_code}, not JSON") from None
    if not isinstance(body, dict):
        raise VerifierError(f"HTTP {response.status_code}, not a JSON object")
    return response.status_code, body
