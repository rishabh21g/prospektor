"""Brave Search API, on the platform's key. Built, and refused by default.

Read on 2026-10-08: the endpoint, header, parameters and response are from
https://api-dashboard.search.brave.com/app/documentation/web-search/get-started. Its terms §3(b)(i)
forbid storing a result "in whole or in part", which keeping a found website on a lead is, so the
chain uses this client only when the operator states the plan grants storage rights.
"""

import httpx

from prospektor.websearch.provider import RESULTS_ASKED, TIMEOUT_S, Candidate, Query, candidates, send

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_KEY_HEADER = "X-Subscription-Token"
BRAVE_USD_PER_1000 = 5.0  # https://brave.com/search/api/, the Search plan, which allows 50 queries per second


class BraveSearch:
    name = "brave_search"

    def __init__(self, key: str):
        self._key = key

    async def search(self, query: Query, http: httpx.AsyncClient) -> list[Candidate]:
        params: dict[str, str | int] = {"q": query.text, "count": RESULTS_ASKED}
        if query.country:
            params["country"] = query.country.upper()
        request = http.build_request(
            "GET", BRAVE_URL, params=params,
            headers={BRAVE_KEY_HEADER: self._key, "Accept": "application/json"}, timeout=TIMEOUT_S,
        )  # fmt: skip
        answer = await send(self.name, request, http)
        web = answer.get("web")
        return candidates(web.get("results") if isinstance(web, dict) else None, "url", "title", "description")
