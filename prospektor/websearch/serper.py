"""Serper (serper.dev): Google results as JSON, on the platform's key.

Read on 2026-10-08: https://serper.dev/ shows the response (`organic[]` with `title`, `link`,
`snippet`; `knowledgeGraph.website`). The request side could not be read at the source, so every
constant named `_UNVERIFIED` is from memory and must be checked before the step is switched on.
"""

import httpx

from prospektor.websearch.provider import RESULTS_ASKED, TIMEOUT_S, Candidate, Query, candidates, send

SERPER_URL_UNVERIFIED = "https://google.serper.dev/search"
SERPER_KEY_HEADER_UNVERIFIED = "X-API-KEY"
# The request body's field names: the query, the country (lower case) and the number of results.
SERPER_BODY_UNVERIFIED = ("q", "gl", "num")
SERPER_RATE_PER_S_UNVERIFIED = 5.0  # the account's limit is not known
SERPER_USD_PER_1000_UNVERIFIED = 1.0  # https://coldiq.com/blog/serper-pricing, a secondary page


class Serper:
    name = "serper"

    def __init__(self, key: str):
        self._key = key

    async def search(self, query: Query, http: httpx.AsyncClient) -> list[Candidate]:
        text, country, count = SERPER_BODY_UNVERIFIED
        body: dict[str, object] = {text: query.text, count: RESULTS_ASKED}
        if query.country:
            body[country] = query.country.lower()
        request = http.build_request(
            "POST", SERPER_URL_UNVERIFIED, json=body, headers={SERPER_KEY_HEADER_UNVERIFIED: self._key}, timeout=TIMEOUT_S
        )
        answer = await send(self.name, request, http)
        panel = answer.get("knowledgeGraph")
        # The site on Google's own panel for the query comes first; it is matched like any other.
        first = candidates([panel] if isinstance(panel, dict) else [], "website", "title", "description")
        return first + candidates(answer.get("organic"), "link", "title", "snippet")
