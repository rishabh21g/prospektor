"""One JSON request to a vendor, with what went wrong said in the framework's terms."""

from typing import Any

import httpx

from prospektor.sources.errors import SourceError


async def json_call(
    http: httpx.AsyncClient, method: str, url: str, *, vendor: str, timeout_s: float, **request: Any
) -> tuple[int, dict[str, Any]]:
    """The status and the JSON object of the answer. A body that is not an object reads as empty
    on an error status and is refused on a success. No message carries the request: a key may be in it."""
    try:
        response = await http.request(method, url, timeout=timeout_s, **request)
    except httpx.TimeoutException:
        raise SourceError(f"{vendor} did not answer in time", retry=True) from None
    except httpx.TransportError:
        raise SourceError(f"{vendor} could not be reached", retry=True) from None
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        return response.status_code, body
    if response.is_success:
        raise SourceError(f"{vendor} sent an answer that is not a JSON object", retry=False)
    return response.status_code, {}
