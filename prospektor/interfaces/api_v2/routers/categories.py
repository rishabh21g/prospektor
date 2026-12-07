"""Categories and regions: search and browse the canonical taxonomy, resolve a place name."""

from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from rapidfuzz import process

from prospektor.core.principal import Principal
from prospektor.discovery import geocode
from prospektor.discovery.categories import _key
from prospektor.discovery.geocode import RegionNotFound
from prospektor.interfaces.api_v2 import seams
from prospektor.interfaces.api_v2.deps import DbSession, Org, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.estimates import remember_places, resolve_place
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.schemas.categories import (
    Category,
    CategoryMatch,
    CategoryMatches,
    CategoryNode,
    CategoryNodes,
    Place,
    Places,
)
from prospektor.pipeline.models import Place as PipelinePlace
from prospektor.taxonomy.mapping import SHARED_FILE, load_mapping
from prospektor.taxonomy.tree import Taxonomy, load

router = APIRouter(tags=["categories"])

Read = Annotated[Principal, Depends(require_scope("read"))]
Match = Literal["exact", "alias", "prefix", "fuzzy"]
CACHE_CONTROL = "private, max-age=300"
# Sources with a mapping file; Overture's names are the canonical ids, so it has every category.
MAPPED_SOURCES = ("alltheplaces", "foursquare_os", *SHARED_FILE)
_FUZZY_SCORE = 70


class Index:
    """The taxonomy as the suggestion box searches it. Built once per taxonomy version."""

    def __init__(self, taxonomy: Taxonomy):
        self.taxonomy = taxonomy
        self.children: dict[str | None, list[str]] = {}
        self.aliases: dict[str, list[str]] = {}
        self.keys: dict[str, str] = {}
        for category in taxonomy.all():
            self.children.setdefault(category.parent, []).append(category.id)
            self.keys.setdefault(_key(category.label), category.id)
            self.keys[category.id] = category.id
            for word in category.synonyms:
                self.aliases.setdefault(_key(word), []).append(category.id)
        self.sources: dict[str, list[str]] = {category_id: ["overture"] for category_id in taxonomy.ids()}
        for source in MAPPED_SOURCES:
            try:
                mapped = {entry.canonical_id for entry in load_mapping(source).entries().values()}
            except (OSError, KeyError):
                continue
            for category_id in mapped & taxonomy.ids():
                self.sources[category_id].append(source)

    def category(self, category_id: str) -> Category:
        found = self.taxonomy.get(category_id)
        return Category(
            id=found.id,
            label=found.label,
            parent_id=found.parent,
            path=self.taxonomy.path(found.id),
            aliases=list(found.synonyms),
            sources=sorted(self.sources.get(found.id, [])),
        )

    def search(self, text: str, limit: int) -> list[tuple[str, Match]]:
        """Alias, exact or singular, stem prefix, then a fuzzy fallback. Best match first."""
        key = _key(text)
        found: dict[str, Match] = {}
        for category_id in self.aliases.get(key, []):
            found.setdefault(category_id, "alias")
        for candidate in (key, key.removesuffix("s")):
            if candidate in self.keys:
                found.setdefault(self.keys[candidate], "exact")
        if key:
            starts = sorted(
                (name for name in self.keys if name.startswith(key) or f"_{key}" in name), key=lambda name: (len(name), name)
            )
            for name in starts:
                found.setdefault(self.keys[name], "prefix")
        if len(found) < limit and key:
            for name, score, _ in process.extract(key, list(self.keys), limit=limit):
                if score >= _FUZZY_SCORE:
                    found.setdefault(self.keys[name], "fuzzy")
        return list(found.items())[:limit]


@lru_cache(maxsize=2)
def _index(version: str) -> Index:
    return Index(load())


def index() -> Index:
    return _index(load().version)


@router.get("/categories")
@route_policy(rate_class="suggest")
async def search_categories(
    response: Response,
    principal: Read,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
    radius_km: Annotated[float | None, Query(gt=0)] = None,
) -> CategoryMatches:
    """Suggestions for what a user typed. `approx_count` stays null until the places lake can be counted."""
    if (lat is None) != (lng is None):
        raise validation_failed({"lat": "send `lat` and `lng` together"})
    found = index()
    response.headers["Cache-Control"] = CACHE_CONTROL
    matches = [
        CategoryMatch(**found.category(category_id).model_dump(), match=match)
        for category_id, match in found.search(q, limit)
    ]
    return CategoryMatches(data=matches)


@router.get("/categories/tree", responses=error_responses("404 not_found"))
@route_policy(rate_class="suggest")
async def category_tree(response: Response, principal: Read, parent: str | None = None) -> CategoryNodes:
    """The children of `parent`, or the top level, by label."""
    found = index()
    if parent is not None and parent not in found.taxonomy:
        raise not_found("No such category.")
    nodes = [
        CategoryNode(**found.category(child).model_dump(), child_count=len(found.children.get(child, [])))
        for child in found.children.get(parent, [])
    ]
    response.headers["Cache-Control"] = CACHE_CONTROL
    return CategoryNodes(data=sorted(nodes, key=lambda node: node.label.lower()))


@router.get("/categories/{category_id}", responses=error_responses("404 not_found"))
@route_policy(rate_class="suggest")
async def get_category(category_id: str, response: Response, principal: Read) -> Category:
    found = index()
    if category_id not in found.taxonomy:
        raise not_found("No such category.")
    response.headers["Cache-Control"] = CACHE_CONTROL
    return found.category(category_id)


@router.get("/regions/resolve", responses=error_responses("422 region_not_found", "503 busy"))
@route_policy(rate_class="suggest")
async def resolve_region(
    principal: Read,
    org: Org,
    session: DbSession,
    geocoder: Annotated[seams.Geocode, Depends(seams.get_geocoder)],
    suggest: Annotated[seams.Suggest, Depends(seams.get_suggester)],
    q: Annotated[str, Query(min_length=3, max_length=300)],
    limit: Annotated[int, Query(ge=1, le=5)] = 5,
) -> Places:
    """The places a name, whole or still being typed, may mean: best match first.

    Each is stored under its own name, so the one chosen resolves to exactly that place when the
    search is estimated and submitted. With no suggestion (coordinates, or the suggester is down)
    the answer is the one place the geocode cache or the geocoder gives.
    """
    found = [] if geocode.is_coordinates(q) else await suggest(q, limit)
    if found:
        await remember_places(session, (PipelinePlace(name=p.name, lat=p.lat, lng=p.lng, bbox=p.bbox) for p in found))
        return Places(
            data=[
                Place(
                    name=p.name, lat=p.lat, lng=p.lng, country=p.country, kind=p.kind,
                    bbox=[p.bbox.west, p.bbox.south, p.bbox.east, p.bbox.north],
                )
                for p in found
            ]
        )  # fmt: skip
    try:
        place = await resolve_place(session, q, geocoder)
    except RegionNotFound as error:
        raise ApiError(422, "region_not_found", str(error)) from None
    bbox = place["bbox"]
    return Places(
        data=[
            Place(
                name=place["name"], lat=place["lat"], lng=place["lng"],
                bbox=[bbox["west"], bbox["south"], bbox["east"], bbox["north"]],
            )
        ]
    )  # fmt: skip
