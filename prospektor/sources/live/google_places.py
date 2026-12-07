"""`google_places`: Places API (New) Text Search on the org's own key.

Storing and exporting what this returns breaches Google's terms; an organisation owner accepts that
in writing before the connector may run. The key is the organisation's own; an organisation that has
none runs on the deployment's key, PROSPEKTOR_GOOGLE_PLACES_API_KEY, when it is set.

One request returns at most 60 places, so a region is covered by rectangles: a probe with the
IDs-only mask finds rectangles holding fewer than 60, and only those are fetched with the paid mask.
"""

import asyncio
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from prospektor.discovery.geocode import haversine_km
from prospektor.sources.base import CallContext, CostEstimate, DiscoveryPage, PlaceQuery
from prospektor.sources.errors import SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.live.google_record import SOURCE, to_record
from prospektor.sources.live.tiling import Tile, quadrants, splittable
from prospektor.sources.record import PlaceRecord
from prospektor.sources.resume import decode_token, encode_token
from prospektor.sources.spec import (
    Capability,
    CostModel,
    CredentialSpec,
    Licence,
    Provides,
    RateLimit,
    SourceSpec,
)
from prospektor.taxonomy.mapping import load_mapping
from prospektor.taxonomy.tree import Taxonomy, load

URL = "https://places.googleapis.com/v1/places:searchText"
KEY_ENV = "PROSPEKTOR_GOOGLE_PLACES_API_KEY"  # GOOGLE_PLACES_API_KEY and GOOGLE_MAPS_API_KEY are read too
ACKNOWLEDGEMENT = "google-places-2026-10"

# Essentials tier. Whether Google bills a paginated IDs-only Text Search at zero is not yet confirmed.
PROBE_MASK = "places.id,places.name,places.attributions,nextPageToken"
# Enterprise tier. Nothing from the Atmosphere tier (reviews, photos, amenities) may be added here.
HARVEST_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.addressComponents,places.location,"
    "places.primaryType,places.types,places.businessStatus,"
    "places.internationalPhoneNumber,places.websiteUri,nextPageToken"
)

PAGE_SIZE = 20
MAX_PAGES = 3
TILE_CAP = PAGE_SIZE * MAX_PAGES  # a rectangle that returns this many is assumed truncated
MIN_TILE_SIDE_M = 200.0  # ESTIMATE
MAX_DEPTH = 8  # ESTIMATE
USD_PER_HARVEST_CALL = Decimal("0.035")
# Each pass is a paid sweep of the whole region: a broad word keeps its most general few.
MAX_PASSES = 3
# A probe that runs long yields an empty page with a token this often, so a restart loses little.
PROBE_CHECKPOINT = 10
_TOKEN_VERSION = 1
_KEY_REASONS = frozenset({"API_KEY_INVALID", "API_KEY_SERVICE_BLOCKED", "API_KEY_HTTP_REFERRER_BLOCKED", "API_KEY_IP_ADDRESS_BLOCKED"})

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class Asked:
    """One pass over the region: a canonical category in Google's words."""

    category_id: str
    text: str
    included_type: str | None


@dataclass
class _State:
    """Where a discovery stands. It is the whole resume token: no credential, nothing else."""

    category: int = 0
    probe: list[Tile] | None = None  # None: this category's pass has not started
    leaves: list[list[Any]] = field(default_factory=list)  # [west, south, east, north, depth, final]
    got: int = 0  # places the first leaf has returned so far
    pages: int = 0
    cursor: str | None = None  # Google's nextPageToken for the first leaf
    seen: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, token: str | None) -> "_State":
        if token is None:
            return cls()
        raw = decode_token(token)
        if raw.get("v") != _TOKEN_VERSION:
            raise SourceError("resume token from another version of the connector", retry=False)
        probe = raw["probe"]
        return cls(
            category=raw["category"],
            probe=None if probe is None else [tuple(tile) for tile in probe],
            leaves=[list(leaf) for leaf in raw["leaves"]],
            got=raw["got"],
            pages=raw["pages"],
            cursor=raw["cursor"],
            seen=set(raw["seen"]),
        )

    def token(self) -> str:
        return encode_token(
            {
                "v": _TOKEN_VERSION,
                "category": self.category,
                "probe": self.probe,
                "leaves": self.leaves,
                "got": self.got,
                "pages": self.pages,
                "cursor": self.cursor,
                "seen": sorted(self.seen),
            }
        )

    def leaf_done(self) -> None:
        self.leaves.pop(0)
        self.got, self.pages, self.cursor = 0, 0, None


def _error(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _is_key_error(error: dict[str, Any]) -> bool:
    reasons = {detail.get("reason") for detail in error.get("details") or [] if isinstance(detail, dict)}
    return bool(reasons & _KEY_REASONS) or "api key" in str(error.get("message", "")).lower()


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None


def check_response(response: httpx.Response, credential: str) -> None:
    """Map Google's answer to the connector framework's errors. The key and the URL never reach a message."""
    status = response.status_code
    if status == 200:
        return
    error = _error(response)
    said = f"{error.get('status') or status}: {str(error.get('message') or '')[:200]}".replace(credential, "[key]")
    if status in (401, 403) or (status == 400 and _is_key_error(error)):
        raise SourceRejected(f"Google refused the key ({said})")
    if status == 429 or status >= 500:
        raise SourceError(f"Google Places is busy ({said})", retry=True, retry_after_s=_retry_after(response))
    raise SourceError(f"Google Places refused the request ({said})", retry=False)


def _rectangle(tile: Tile) -> dict[str, Any]:
    west, south, east, north, _ = tile
    return {"low": {"latitude": south, "longitude": west}, "high": {"latitude": north, "longitude": east}}


def request_body(asked: Asked, tile: Tile, cursor: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "textQuery": asked.text,
        "pageSize": PAGE_SIZE,
        # A restriction, not a bias: a bias can return places outside the rectangle.
        "locationRestriction": {"rectangle": _rectangle(tile)},
    }
    if asked.included_type:
        body |= {"includedType": asked.included_type, "strictTypeFiltering": True}
    if cursor:
        body["pageToken"] = cursor
    return body


def _exact_types() -> dict[str, str]:
    """canonical id -> Google's own type, where the mapping says they are the same."""
    exact: dict[str, str] = {}
    for google_type, mapped in sorted(load_mapping(SOURCE).entries().items()):
        if mapped.relation == "exact":
            exact.setdefault(mapped.canonical_id, google_type)
    return exact


def _broadest(category_ids: list[str], taxonomy: Taxonomy, exact: dict[str, str]) -> list[str]:
    """The ids without an ancestor also asked, since a pass for the parent finds them; an id with a
    Google type of its own stays, as its pass is filtered by that type."""
    asked = set(category_ids)

    def covered(c: str) -> bool:
        return c in taxonomy and c not in exact and bool(asked & set(taxonomy.path(c)[:-1]))

    return [c for c in dict.fromkeys(category_ids) if not covered(c)]


def passes(category_ids: list[str], limit: int | None = None) -> list[Asked]:
    """A pass per canonical category, at most `limit` (default `MAX_PASSES`): its label as the text,
    and Google's own type when the mapping has one.

    A broad word resolves to many categories; the passes kept are those Google can filter by type,
    then the most general ones (more descendants, nearer the root, shorter label).
    """
    taxonomy, exact = load(), _exact_types()

    def label(category_id: str) -> str:
        return taxonomy.get(category_id).label if category_id in taxonomy else category_id.replace("_", " ")

    def generality(category_id: str) -> tuple:
        known = category_id in taxonomy
        below = len(taxonomy.expand([category_id])) if known else 1
        return (category_id not in exact, -below, taxonomy.depth(category_id) if known else 99, len(label(category_id)), category_id)

    wanted = _broadest(category_ids, taxonomy, exact)
    kept = set(sorted(wanted, key=generality)[: limit or MAX_PASSES])
    return [Asked(category_id=c, text=label(c).lower(), included_type=exact.get(c)) for c in wanted if c in kept]


class GooglePlacesConnector:
    spec = SourceSpec(
        name=SOURCE,
        kind="live",
        capabilities=frozenset({Capability.DISCOVER}),
        provides=frozenset({Provides.PHONE, Provides.WEBSITE, Provides.COORDINATES, Provides.CLOSURE}),
        credential=CredentialSpec(scope="org", provider=SOURCE, env_var=KEY_ENV, env_aliases=("GOOGLE_MAPS_API_KEY",)),
        cost=CostModel(
            unit="request",
            usd_per_1000=USD_PER_HARVEST_CALL * 1000,
            free_per_month=1000,
            billed_to="org",
            source_url="https://developers.google.com/maps/billing-and-pricing/pricing",
        ),
        rate_limit=RateLimit(requests_per_second=5, concurrency=4, bucket="credential"),  # ESTIMATE
        timeout_s=15.0,  # ESTIMATE
        licence=Licence(
            name="Google Maps Platform Terms (storing and exporting this data is not permitted by them)",
            url="https://cloud.google.com/maps-platform/terms",
            attribution="Source: Google",
            resale="customer_risk",
        ),
        data_scope="org",
        default_enabled=False,
        acknowledgement=ACKNOWLEDGEMENT,
        verified=False,
    )

    def __init__(
        self,
        *,
        client: Callable[[], httpx.AsyncClient] = httpx.AsyncClient,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._client = client  # only `check` opens one; a search uses the caller's
        self._sleep = sleep
        self._clock = clock
        self._now = now
        self._next_request_at = 0.0

    # One request

    async def _pace(self) -> None:
        """At most `requests_per_second` from this process, whichever org is asking."""
        wait = self._next_request_at - self._clock()
        if wait > 0:
            await self._sleep(wait)
        self._next_request_at = self._clock() + 1 / self.spec.rate_limit.requests_per_second

    async def _post(self, http: httpx.AsyncClient, credential: str, mask: str, body: dict[str, Any]) -> dict[str, Any]:
        # The key travels in a header, never in the URL.
        headers = {"X-Goog-Api-Key": credential, "X-Goog-FieldMask": mask}
        try:
            response = await http.post(URL, json=body, headers=headers, timeout=self.spec.timeout_s)
        except httpx.TimeoutException:
            raise SourceError("Google Places did not answer in time", retry=True) from None
        except httpx.HTTPError:
            raise SourceError("Google Places could not be reached", retry=True) from None
        check_response(response, credential)
        try:
            answer = response.json()
        except ValueError:
            raise SourceError("Google Places sent an answer that is not JSON", retry=False) from None
        if not isinstance(answer, dict):
            raise SourceError("Google Places sent an answer that is not an object", retry=False)
        return answer

    async def _call(
        self, asked: Asked, tile: Tile, mask: str, cursor: str | None, ctx: CallContext
    ) -> dict[str, Any]:
        if self._now() >= ctx.deadline:
            raise SourceError("the search's deadline passed before Google Places finished", retry=False)
        # Every request counts against the request cap; only a harvest request is priced.
        ctx.budget.spend(1, USD_PER_HARVEST_CALL if mask == HARVEST_MASK else Decimal(0))
        await self._pace()
        return await self._post(ctx.http, ctx.credential or "", mask, request_body(asked, tile, cursor))

    # The contract

    async def check(self, credential: str, http: httpx.AsyncClient | None = None) -> None:
        """One IDs-only request. Raises SourceRejected for a key Google will not serve."""
        body = {"textQuery": "cafe", "pageSize": 1}
        if http is not None:
            await self._post(http, credential, PROBE_MASK, body)
            return
        async with self._client() as opened:
            await self._post(opened, credential, PROBE_MASK, body)

    def estimate(self, query: PlaceQuery) -> CostEstimate:
        """A range before any call: the open sources' count ÷ 20 paid requests, up to three times that.

        The request range also counts the probe, which asks about as many pages again.
        """
        asked, wanted = passes(query.category_ids), _broadest(query.category_ids, load(), _exact_types())
        pages = max(1, math.ceil((query.expected_places or 0) / PAGE_SIZE)) * max(1, len(asked))
        cut = len(asked) < len(wanted)
        return CostEstimate(
            requests_min=2 * pages,
            requests_max=6 * pages,
            usd_min=USD_PER_HARVEST_CALL * pages,
            usd_max=USD_PER_HARVEST_CALL * pages * 3,
            note=f"Google Places asks about {len(asked)} of {len(wanted)} categories: "
            + ", ".join(a.text for a in asked) + "." if cut else None,
        )

    async def search(
        self, query: PlaceQuery, ctx: CallContext, resume_token: str | None = None
    ) -> AsyncIterator[DiscoveryPage]:
        if not ctx.credential:
            raise SourceRejected("google_places runs on the organisation's own key, and none was given")
        if not ctx.budget.capped:
            raise SourceBudgetExceeded("google_places does not run without a request cap")
        state = _State.load(resume_token)
        resumed = resume_token is not None
        asked_for = passes(query.category_ids)
        box = query.bbox
        while state.category < len(asked_for):
            asked = asked_for[state.category]
            if state.probe is None:
                state.probe = [(box.west, box.south, box.east, box.north, 0)]
            probed = 0
            while state.probe:
                await self._probe(asked, state, ctx)
                probed += 1
                if state.probe and probed % PROBE_CHECKPOINT == 0:
                    yield DiscoveryPage(records=[], resume_token=state.token())
            while state.leaves:
                records = await self._harvest(asked, state, query, ctx, resumed)
                resumed = False
                last = not state.leaves and state.category + 1 >= len(asked_for)
                yield DiscoveryPage(records=records, resume_token=None if last else state.token())
            state.category += 1
            state.probe = None

    # Probe and harvest

    async def _probe(self, asked: Asked, state: _State, ctx: CallContext) -> None:
        """Ask how many places the first queued rectangle holds; split it, or keep it as a leaf."""
        tile = state.probe[0]
        ids: list[str] = []
        cursor = None
        for _ in range(MAX_PAGES):
            answer = await self._call(asked, tile, PROBE_MASK, cursor, ctx)
            ids += [place["id"] for place in answer.get("places") or [] if place.get("id")]
            cursor = answer.get("nextPageToken")
            if not cursor:
                break
        state.probe.pop(0)
        if len(ids) >= TILE_CAP and splittable(tile, min_side_m=MIN_TILE_SIDE_M, max_depth=MAX_DEPTH):
            state.probe[:0] = quadrants(tile)
            return
        if len(ids) >= TILE_CAP:
            ctx.emit(_truncated(asked))
        # A leaf whose places were all returned already (a tile edge, an earlier category) is not paid for.
        if set(ids) - state.seen:
            state.leaves.append([*tile, False])

    async def _harvest(
        self, asked: Asked, state: _State, query: PlaceQuery, ctx: CallContext, resumed: bool
    ) -> list[PlaceRecord]:
        """One paid page of the first leaf."""
        leaf = state.leaves[0]
        tile, final = tuple(leaf[:5]), leaf[5]
        try:
            answer = await self._call(asked, tile, HARVEST_MASK, state.cursor, ctx)
        except SourceError as error:
            if error.retry or not (resumed and state.cursor):
                raise
            # A page token stored before a restart was refused: the leaf starts again from its first page.
            state.got, state.pages, state.cursor = 0, 0, None
            answer = await self._call(asked, tile, HARVEST_MASK, None, ctx)
        places = answer.get("places") or []
        state.got += len(places)
        state.pages += 1
        state.cursor = answer.get("nextPageToken")
        records = self._records(places, asked, query, state)
        if not state.cursor or state.pages >= MAX_PAGES:
            full = state.got >= TILE_CAP
            state.leaf_done()
            # The probe counted fewer than the cap and the paid call hit it: split once, then accept.
            if full and not final and splittable(tile, min_side_m=MIN_TILE_SIDE_M, max_depth=MAX_DEPTH):
                state.leaves[:0] = [[*quarter, True] for quarter in quadrants(tile)]
            elif full:
                ctx.emit(_truncated(asked))
        return records

    def _records(self, places: list[dict[str, Any]], asked: Asked, query: PlaceQuery, state: _State) -> list[PlaceRecord]:
        today = self._now().date()
        only_country = query.countries[0] if len(query.countries) == 1 else None
        mapping = load_mapping(SOURCE)
        records = []
        for place in places:
            place_id = place.get("id")
            if not place_id or place_id in state.seen:
                continue
            state.seen.add(place_id)
            record = to_record(
                place, fetched_at=today, mapping=mapping, asked_category=asked.category_id, fallback_country=only_country
            )
            if record is None or record.operating_status == "permanently_closed":
                continue
            if query.center and query.radius_km is not None:
                # Google restricts by rectangle only; the circle is cut here, as the local pipeline does for Overture.
                if haversine_km(query.center[0], query.center[1], record.lat, record.lng) > query.radius_km:
                    continue
            records.append(record)
        return records

    async def aclose(self) -> None:
        return None


def _truncated(asked: Asked) -> str:
    return (
        f"Google Places: an area too small to divide further still held {TILE_CAP} or more results for "
        f"'{asked.text}'; some may be missing."
    )
