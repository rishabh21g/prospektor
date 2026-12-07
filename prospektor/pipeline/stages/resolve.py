"""resolve: candidates to stored leads, after dedupe, the rules and the limit."""

import asyncio
from collections import Counter
from collections.abc import Sequence

from prospektor.core.dedupe import dedupe
from prospektor.discovery.geocode import haversine_km
from prospektor.pipeline.events import DiscoverCompleted
from prospektor.pipeline.models import Plan, Removed, ResolveOutcome, Search
from prospektor.pipeline.ports import Ports
from prospektor.pipeline.rules import apply_rules
from prospektor.sources.record import PlaceRecord


async def resolve(search: Search, plan: Plan, ports: Ports, live: Sequence[PlaceRecord] = ()) -> ResolveOutcome:
    """Deterministic against the plan's pinned release, so a retry stores the same leads and adds none.

    `live` is what the search's live sources returned (the stored `discover` pages): they are
    resolved with the bulk records, in one pass.
    """
    area, places = plan.region, ports.places
    release = plan.release_for(places.source)
    # Only a Places that resolves records (the lake) can take them; nothing else is ever handed any.
    extra = (list(live),) if live else ()
    leads = await asyncio.to_thread(
        places.candidates, area.bbox, release, plan.categories, search.min_confidence, *extra
    )
    if area.radius_km is not None:
        leads = [
            lead for lead in leads if haversine_km(area.lat, area.lng, lead.lat, lead.lng) <= area.radius_km
        ]
    found = len(leads)

    # Rules before the limit so suppressed leads don't use up places, and before the crawl
    # so a suppressed site is never fetched.
    removed = Removed()
    leads = apply_rules(await asyncio.to_thread(dedupe, leads), ports.suppression, search.include_personal, removed)
    leads = sorted(leads, key=lambda lead: lead.confidence, reverse=True)
    if search.limit is not None:
        leads = leads[: search.limit]

    lead_ids = await ports.leads.add(search.id, leads)
    if search.crawl:
        postcodes = await asyncio.to_thread(places.place_postcodes, area.bbox, release)
        await ports.scratch.save_postcodes(search.id, postcodes)
    await ports.events.emit(
        search.id,
        DiscoverCompleted(found=found, leads=len(leads), by_source={places.source: found} | Counter(r.source for r in live)),
    )
    return ResolveOutcome(
        found=found,
        lead_ids=lead_ids,
        emails_before_crawl=sum(1 for lead in leads if lead.emails),
        phones_before_crawl=sum(1 for lead in leads if lead.phones),
        removed=removed,
    )
