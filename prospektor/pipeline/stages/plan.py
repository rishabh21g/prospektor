"""plan: the region, the categories and the release this search reads."""

import asyncio

from prospektor.core.models import Region
from prospektor.discovery import geocode
from prospektor.pipeline.events import (
    PlanCategories,
    PlanRegion,
    PlanSources,
    SearchStarted,
    StageStarted,
)
from prospektor.pipeline.models import Place, Plan, Search
from prospektor.pipeline.ports import GeocodeCache, Ports
from prospektor.taxonomy.resolve import resolve_categories


async def _region(search: Search, geocodes: GeocodeCache) -> Region:
    if geocode.is_coordinates(search.region):
        return geocode.region_of(search.region, search.radius_km, None)
    key = geocode.cache_key(search.region)
    place = await geocodes.get(key)
    if place is None:
        place = Place.model_validate(await asyncio.to_thread(geocode.lookup, search.region))
        await geocodes.put(key, place)
    return geocode.region_of(search.region, search.radius_km, place.model_dump())


async def plan(search: Search, ports: Ports) -> Plan:
    """Raises RegionNotFound or UnknownCategory; either ends the search, and its message is what the user sees."""
    places = ports.places
    await ports.events.emit(search.id, SearchStarted())
    # The geocoder and the release catalog are separate services, so both are asked at once.
    region, release = await asyncio.gather(_region(search, ports.geocodes), asyncio.to_thread(places.release))
    await ports.events.emit(
        search.id, PlanRegion(name=region.name, lat=region.lat, lng=region.lng, bbox=region.bbox)
    )

    if not await asyncio.to_thread(places.is_local, region.bbox, release):
        await ports.events.emit(search.id, StageStarted(stage="download"))
    vocabulary = await asyncio.to_thread(places.vocabulary, region.bbox, release)
    categories = resolve_categories(search.category, also=frozenset(vocabulary))
    await ports.events.emit(search.id, PlanCategories(categories=categories))
    await ports.events.emit(search.id, PlanSources(used=[places.source]))
    return Plan(region=region, categories=categories, releases={places.source: release})
