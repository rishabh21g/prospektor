"""A stand-in for Google's Text Search (New): a point set behind `httpx.MockTransport`. No network."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from prospektor.core.models import BBox
from prospektor.sources.base import CallContext, PlaceQuery
from prospektor.sources.budget import Budget
from prospektor.sources.live.google_places import HARVEST_MASK, PROBE_MASK, URL, GooglePlacesConnector

KEY = "test-key-not-a-real-one"
LEEDS = BBox(west=-1.60, south=53.76, east=-1.48, north=53.84)


def place(place_id: str, lat: float, lng: float, **fields: Any) -> dict[str, Any]:
    """A place as the harvest mask returns it."""
    return {
        "id": place_id,
        "displayName": {"text": fields.pop("name", f"Practice {place_id}")},
        "formattedAddress": f"{place_id} High Street, Leeds LS1 4AP, UK",
        "addressComponents": [
            {"longText": "Leeds", "shortText": "Leeds", "types": ["postal_town"]},
            {"longText": "LS1 4AP", "shortText": "LS1 4AP", "types": ["postal_code"]},
            {"longText": "United Kingdom", "shortText": "GB", "types": ["country", "political"]},
        ],
        "location": {"latitude": lat, "longitude": lng},
        "primaryType": "dentist",
        "types": ["dentist", "health", "point_of_interest"],
        "businessStatus": "OPERATIONAL",
        "internationalPhoneNumber": "+44 113 496 0000",
        "websiteUri": f"https://{place_id}.example",
    } | fields


def grid(count: int, box: BBox, prefix: str = "g") -> list[dict[str, Any]]:
    """`count` places spread evenly over the box, none on an edge."""
    side = int(count**0.5) + 1
    found = []
    for index in range(count):
        row, col = divmod(index, side)
        lat = box.south + (box.north - box.south) * (row + 0.5) / side
        lng = box.west + (box.east - box.west) * (col + 0.5) / side
        found.append(place(f"{prefix}{index:04d}", lat, lng))
    return found


@dataclass
class FakeGoogle:
    """Answers like the API: at most 60 per rectangle, 20 a page, the mask decides the fields."""

    places: list[dict[str, Any]]
    key: str = KEY
    requests: list[dict[str, Any]] = field(default_factory=list)
    fail_next: list[httpx.Response] = field(default_factory=list)
    stale_cursors: bool = False
    probe_limit: int = 60  # below 60: the probe undercounts, as when ranking differs between two calls

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport())

    @property
    def probes(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["mask"] == PROBE_MASK]

    @property
    def harvests(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["mask"] == HARVEST_MASK]

    def _inside(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        rectangle = body.get("locationRestriction", {}).get("rectangle")
        found = self.places
        if rectangle:
            low, high = rectangle["low"], rectangle["high"]
            found = [
                p for p in found
                if low["latitude"] <= p["location"]["latitude"] <= high["latitude"]
                and low["longitude"] <= p["location"]["longitude"] <= high["longitude"]
            ]  # fmt: skip
        if body.get("includedType"):
            found = [p for p in found if body["includedType"] in p["types"]]
        return sorted(found, key=lambda p: p["id"])[:60]

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL and request.method == "POST"
        assert "key=" not in str(request.url)
        body = json.loads(request.content)
        mask = request.headers["X-Goog-FieldMask"]
        self.requests.append({"mask": mask, "body": body, "key": request.headers.get("X-Goog-Api-Key")})
        if self.fail_next:
            return self.fail_next.pop(0)
        if request.headers.get("X-Goog-Api-Key") != self.key:
            return httpx.Response(
                400,
                json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid. Please pass a valid API key.",
                                "details": [{"reason": "API_KEY_INVALID"}]}},
            )  # fmt: skip
        start = 0
        if body.get("pageToken"):
            if self.stale_cursors:
                self.stale_cursors = False
                return httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT", "message": "Invalid page token."}})
            start = int(body["pageToken"])
        size = body.get("pageSize", 20)
        inside = self._inside(body)
        if mask == PROBE_MASK:
            inside = inside[: self.probe_limit]
        page = inside[start : start + size]
        if mask == PROBE_MASK:
            page = [{"id": p["id"], "name": f"places/{p['id']}"} for p in page]
        answer: dict[str, Any] = {"places": page} if page else {}
        if start + size < len(inside):
            answer["nextPageToken"] = str(start + size)
        return httpx.Response(200, json=answer)


def connector() -> GooglePlacesConnector:
    """No pacing: the tests do not wait."""

    async def no_sleep(_: float) -> None:
        return None

    return GooglePlacesConnector(sleep=no_sleep, clock=lambda: 0.0)


def query(box: BBox = LEEDS, **changes: Any) -> PlaceQuery:
    return PlaceQuery(bbox=box, category_ids=["dental_clinic"], countries=["GB"], **changes)


def context(
    google: FakeGoogle,
    *,
    max_calls: int | None = 10_000,
    max_usd: Decimal | None = None,
    credential: str | None = KEY,
    messages: list[str] | None = None,
    spent: tuple[int, Decimal] = (0, Decimal(0)),
) -> CallContext:
    said = messages if messages is not None else []
    return CallContext(
        org_id="org_test",
        search_id="srch_test",
        budget=Budget("google_places", max_calls, max_usd, calls=spent[0], usd=spent[1]),
        deadline=datetime.now(UTC) + timedelta(minutes=10),
        http=google.client(),
        credential=credential,
        emit=said.append,
    )
