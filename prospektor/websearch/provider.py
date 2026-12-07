"""What a web-search provider is to the website stage: a query in, candidates out."""

from typing import Protocol

import httpx
from pydantic import BaseModel

RESULTS_ASKED = 10
TIMEOUT_S = 15.0
# Not yet confirmed against either live API: which statuses say the platform's key is refused or out of credit.
REFUSED_STATUSES_UNVERIFIED = frozenset({401, 402, 403})


class Query(BaseModel, frozen=True):
    text: str
    country: str | None = None  # ISO 3166-1 alpha-2, as the lead carries it


class Candidate(BaseModel, frozen=True):
    """One result, in the provider's order. Untrusted text: it is matched and shown to the model, never obeyed."""

    url: str
    title: str = ""
    snippet: str = ""


class ProviderRefused(Exception):
    """The provider refused the platform's key: every call would fail the same way."""


class ProviderUnavailable(Exception):
    """A rate limit, a server error, no connection or an unreadable answer: worth another attempt."""


class SearchProvider(Protocol):
    name: str  # the `source` a found website is stored under

    async def search(self, query: Query, http: httpx.AsyncClient) -> list[Candidate]:
        """Raises ProviderRefused or ProviderUnavailable. An empty list is an answer."""
        ...


def answer_of(name: str, response: httpx.Response) -> dict:
    """The JSON body of a successful call. Nothing of the request, which carries the key, is put in an error."""
    if response.status_code in REFUSED_STATUSES_UNVERIFIED:
        raise ProviderRefused(f"{name} answered {response.status_code}")
    if response.status_code >= 400:
        raise ProviderUnavailable(f"{name} answered {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise ProviderUnavailable(f"{name} did not answer in JSON") from None
    if not isinstance(body, dict):
        raise ProviderUnavailable(f"{name} answered with something that is not an object")
    return body


async def send(name: str, request: httpx.Request, http: httpx.AsyncClient) -> dict:
    try:
        response = await http.send(request)
    except httpx.HTTPError as error:
        raise ProviderUnavailable(f"{name} could not be reached ({type(error).__name__})") from None
    return answer_of(name, response)


def candidates(items: object, url: str, title: str, snippet: str) -> list[Candidate]:
    """The results of a provider's list, skipping anything that is not a result with a link."""
    found = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get(url), str) and item[url]:
            found.append(Candidate(url=item[url], title=str(item.get(title) or ""), snippet=str(item.get(snippet) or "")))
    return found
