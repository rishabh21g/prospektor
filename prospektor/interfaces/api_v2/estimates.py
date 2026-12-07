"""`POST /searches/estimate`: the region, the categories, a count where one can be made, the cost.

A customer-key source the search names adds a line of what it may ask of the org's own key; it is
never called for an estimate.

The count comes from an Overture extract the local pipeline left on this machine; an area with none
has `candidates: null`, the shape the reference gives for "no count".
"""

import asyncio
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import credits
from prospektor.core.models import Region
from prospektor.discovery import geocode
from prospektor.interfaces.api_v2.schemas.searches import (
    Candidates,
    CostLine,
    Estimate,
    EstimateCategory,
    EstimateCost,
    EstimateRegion,
    LeadRange,
    ProviderCalls,
    SearchParams,
)
from prospektor.interfaces.api_v2.seams import Geocode, PlaceCount, PlaceCounts
from prospektor.pipeline.models import Place
from prospektor.sources.base import PlaceQuery
from prospektor.sources.enablement import REASONS, OrgSourceState, month_room, refusal, search_cap
from prospektor.sources.registry import Registry
from prospektor.storage import org_sources, source_usage
from prospektor.storage.caches import PgGeocodeCache
from prospektor.taxonomy.resolve import resolve_categories
from prospektor.taxonomy.tree import Taxonomy, load

# An estimate: the share of candidates a search keeps after dedupe and the rules. To be measured.
KEPT_AT_LEAST = 0.75
NO_COUNT = "No candidate count for this area yet: the estimate shows the cost per lead only."


async def resolve_place(session: AsyncSession, query: str, geocoder: Geocode) -> dict:
    """The geocode cache first; a miss asks the geocoder and stores a found place. Raises RegionNotFound."""
    cache = PgGeocodeCache(session)
    key = geocode.cache_key(query)
    place = await cache.get(key)
    if place is None:
        place = await geocoder(query)
        await cache.put(key, place)
    return place.model_dump(mode="json")


async def remember_places(session: AsyncSession, places: Iterable[Place]) -> None:
    """Store each suggested place under its own name, so choosing one resolves to exactly it."""
    cache = PgGeocodeCache(session)
    for place in places:
        await cache.put(geocode.cache_key(place.name), place)


async def resolve_region(session: AsyncSession, params: SearchParams, geocoder: Geocode) -> Region:
    if geocode.is_coordinates(params.region):
        return geocode.region_of(params.region, params.radius_km, None)
    return geocode.region_of(params.region, params.radius_km, await resolve_place(session, params.region, geocoder))


def requested_categories(params: SearchParams) -> str:
    """`category` and `categories` as one text: what the estimate counts is what the worker's plan resolves."""
    return ",".join([*([params.category] if params.category else []), *(params.categories or [])])


def category_ids(params: SearchParams, taxonomy: Taxonomy) -> list[str]:
    """Raises UnknownCategory, for an id as for free text."""
    return resolve_categories(requested_categories(params), taxonomy)


def cost_lines(params: SearchParams, costs: credits.Costs) -> list[CostLine]:
    lines = [CostLine(metric="lead", unit_cost=costs.per_lead)]
    if params.icp:
        lines.append(CostLine(metric="scored_lead", unit_cost=costs.per_scored_lead))
    if params.verify or params.only_verified:
        lines.append(CostLine(metric="verified_email", unit_cost=costs.per_verified_email))
    if params.find_emails:
        lines.append(CostLine(metric="found_email", unit_cost=costs.per_found_email))
    return lines


def build(
    params: SearchParams,
    region: Region,
    categories: list[EstimateCategory],
    counted: PlaceCount | None,
    balance: int,
    costs: credits.Costs,
) -> Estimate:
    """Pure: the answer from what was resolved, counted and read."""
    lines = cost_lines(params, costs)
    unit = sum(line.unit_cost for line in lines)
    most = None if counted is None else min(counted.total, params.limit or counted.total)
    ceiling = most if most is not None else params.limit
    affordable = balance // unit if unit else ceiling
    warnings = [] if counted is not None else [NO_COUNT]
    if unit and balance < unit:
        warnings.append("The balance does not cover one lead of this search.")
    elif most is not None and affordable is not None and affordable < most:
        warnings.append(f"Balance covers {affordable} of up to {most} leads.")
    bbox = region.bbox
    return Estimate(
        region=EstimateRegion(name=region.name, lat=region.lat, lng=region.lng, bbox=[bbox.west, bbox.south, bbox.east, bbox.north]),
        categories=categories,
        candidates=None if counted is None else Candidates(
            total=counted.total, by_source={counted.source: counted.total}, exact=True, points=counted.points
        ),
        expected_leads=None if most is None else LeadRange(low=int(most * KEPT_AT_LEAST), high=most),
        cost=EstimateCost(unit=unit, max=None if ceiling is None else ceiling * unit, breakdown=lines),
        balance=balance,
        affordable_leads=affordable,
        warnings=warnings,
    )


def _least(a: Any, b: Any) -> Any:
    return b if a is None else a if b is None else min(a, b)


def provider_line(
    connector: Any, params: SearchParams, query: PlaceQuery, state: OrgSourceState, *, available: bool, month_calls: int
) -> tuple[ProviderCalls | None, str | None]:
    """Pure: the most a search may ask of the org's key and what that costs, or why the source would not run.

    The connector's upper estimate, cut to the caps that would stop it: the search's, then the month's.
    """
    name = connector.spec.name
    budget = (params.source_budgets or {}).get(name)
    budget = budget.model_dump() if budget else None
    refused = refusal(connector.spec, state, available=available, named=True, budget=budget, month_calls=month_calls)
    if refused:
        return None, f"`{name}` would not be used: {REASONS[refused]}."
    range_ = connector.estimate(query)
    max_calls, max_usd = search_cap(state, budget)
    calls = _least(_least(range_.requests_max, max_calls), month_room(state, month_calls))
    usd = _least(None if range_.usd_max is None else Decimal(str(range_.usd_max)), max_usd)
    line = ProviderCalls(source=name, key_owner="customer", calls=calls, est_cost_usd=None if usd is None else float(usd))
    notes = [range_.note] if range_.note else []
    if calls < range_.requests_min:
        notes.append(f"`{name}` may stop before the area is covered: its cap allows {calls} requests.")
    return line, " ".join(notes) or None


async def provider_lines(
    session: AsyncSession, org_id: str, params: SearchParams, known: Registry, query: PlaceQuery
) -> tuple[list[ProviderCalls], list[str]]:
    """One line per customer-key source the search names; bulk sources cost the org nothing."""
    lines, warnings = [], []
    for name in sorted(set(params.sources or ())):
        if name not in known.names() or known.get(name).spec.cost.billed_to != "org":
            continue
        state = await org_sources.state(session, org_id, name)
        used = await source_usage.month_calls(session, org_id, name) if month_room(state, 0) is not None else 0
        line, warning = provider_line(
            known.get(name), params, query, state, available=known.enabled(name), month_calls=used
        )
        lines += [line] if line else []
        warnings += [warning] if warning else []
    return lines, warnings


async def estimate(
    session: AsyncSession,
    org_id: str,
    params: SearchParams,
    geocoder: Geocode,
    counts: PlaceCounts,
    known: Registry | None = None,
) -> Estimate:
    taxonomy = load()
    wanted = category_ids(params, taxonomy)
    region = await resolve_region(session, params, geocoder)
    # The count runs in a thread on local files while the balance is read: neither waits for the other.
    counting = asyncio.create_task(counts.count(region.bbox, taxonomy.expand(wanted), params.min_confidence))
    try:
        held = await credits.balance(session, org_id)
    except BaseException:
        counting.cancel()
        raise
    categories = [EstimateCategory(id=category, label=taxonomy.get(category).label) for category in wanted]
    counted = await counting
    found = build(params, region, categories, counted, held.balance, credits.load_costs())
    if known is not None:
        query = PlaceQuery(
            bbox=region.bbox, category_ids=wanted, limit=params.limit, expected_places=counted.total if counted else None
        )
        found.provider_calls, warnings = await provider_lines(session, org_id, params, known, query)
        found.warnings += warnings
    return found
