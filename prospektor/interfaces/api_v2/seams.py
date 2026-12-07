"""The search routes' ways out of the process, as dependencies a test overrides (`app.dependency_overrides`).

The cancel announcement, the geocoder, the local place counts and the stream's channel. The queue
send of a submit goes through `queue.send_after_commit`.
"""

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends
from pydantic import BaseModel

from prospektor.core.models import BBox
from prospektor.core.ratelimit import Bucket, Rate, source_bucket_key
from prospektor.discovery import geocode, overture, photon
from prospektor.interfaces.api_v2.deps import get_resources
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.sse import RedisChannel, StreamTimings, Subscribe
from prospektor.lake.regions import RegionFiles
from prospektor.pipeline.models import Place
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.storage.redis import RedisCoordination
from prospektor.workers.runtime import get_worker_settings
from prospektor.workers.submit import CancelRequest, announce_cancel

logger = logging.getLogger(__name__)

GEOCODER_RATE = Rate(per_second=1, burst=1)
# Photon's public server is fair use, not a contract: the whole fleet stays well under what one person types.
SUGGEST_RATE = Rate(per_second=5, burst=10)
COUNT_TIMEOUT_S = 5.0
MAX_POINTS = 500
_COUNTS_AT_ONCE = 2

Announce = Callable[[str, str, CancelRequest], Awaitable[None]]
Geocode = Callable[[str], Awaitable[Place]]
Suggest = Callable[[str, int], Awaitable[list[photon.Suggestion]]]


def get_announce(resources: Annotated[Resources, Depends(get_resources)]) -> Announce:
    async def announce(org_id: str, search_id: str, request: CancelRequest) -> None:
        if resources.redis is None:
            raise RuntimeError("No Redis to announce a cancel on.")
        await announce_cancel(RedisCoordination(resources.redis), org_id, search_id, request)

    return announce


def get_geocoder(resources: Annotated[Resources, Depends(get_resources)]) -> Geocode:
    """The geocoder on a cache miss, under its one request per second. Raises `geocode.RegionNotFound`."""

    async def ask(query: str) -> Place:
        bucket = Bucket(source_bucket_key("nominatim"), GEOCODER_RATE)
        decision = await resources.limiter.take([bucket])
        if not decision.allowed:
            retry = str(max(1, decision.retry_after_seconds))
            raise ApiError(503, "busy", "The geocoder is busy. Try again in a moment.", headers={"Retry-After": retry})
        return Place.model_validate(await asyncio.to_thread(geocode.lookup, query))

    return ask


def get_suggester(resources: Annotated[Resources, Depends(get_resources)]) -> Suggest:
    """Places for a name being typed. Nothing when Photon is busy or down: the caller
    then asks the geocoder for the one place, as it did before there were suggestions."""

    async def ask(query: str, limit: int) -> list[photon.Suggestion]:
        decision = await resources.limiter.take([Bucket(source_bucket_key("photon"), SUGGEST_RATE)])
        if not decision.allowed:
            return []
        try:
            return await asyncio.to_thread(photon.search, query, limit)
        except (httpx.HTTPError, ValueError, TypeError) as error:
            logger.warning("place suggestions failed: %s", type(error).__name__)
            return []

    return ask


class PlaceCount(BaseModel):
    total: int
    points: list[list[float]]  # [lng, lat], at most MAX_POINTS
    source: str = "overture"


class PlaceCounts:
    """Counts over the Overture region file a search already left in the places lake. Never downloads.

    `home` is `PROSPEKTOR_LAKE_CACHE_DIR`, the directory `worker-search` writes; an area nobody searched has no count.
    """

    def __init__(self, home: Path):
        self._home = home
        self._regions = RegionFiles(OvertureConnector(), home)
        self._slots = asyncio.Semaphore(_COUNTS_AT_ONCE)

    def _release(self) -> str | None:
        """The release already known here; the catalogue is not asked."""
        pinned = os.environ.get("PROSPEKTOR_OVERTURE_RELEASE")
        if pinned:
            return pinned
        record = self._home / "overture" / "release.json"
        try:
            return json.loads(record.read_text())["release"]
        except (OSError, ValueError, KeyError):
            return None

    def _count(self, bbox: BBox, categories: list[str], min_confidence: float) -> PlaceCount | None:
        release = self._release()
        if release is None:
            return None
        extract = self._regions.local_file(release, bbox)
        if extract is None:
            return None
        rows = overture.query_places(extract, categories, min_confidence)
        step = max(1, -(-len(rows) // MAX_POINTS))
        points = [[round(row["lng"], 6), round(row["lat"], 6)] for row in rows[::step]]
        return PlaceCount(total=len(rows), points=points[:MAX_POINTS])

    async def count(self, bbox: BBox, categories: list[str], min_confidence: float) -> PlaceCount | None:
        """None: no local data for this area, or the count did not finish in time."""
        try:
            async with self._slots:
                counting = asyncio.to_thread(self._count, bbox, categories, min_confidence)
                return await asyncio.wait_for(counting, COUNT_TIMEOUT_S)
        except Exception:
            logger.warning("Place count failed or timed out", exc_info=True)
            return None


_place_counts: PlaceCounts | None = None


def get_place_counts() -> PlaceCounts:
    global _place_counts
    if _place_counts is None:
        _place_counts = PlaceCounts(get_worker_settings().lake_cache_dir)
    return _place_counts


def get_subscribe(resources: Annotated[Resources, Depends(get_resources)]) -> Subscribe:
    """The live channel of an event stream; without Redis the stream polls Postgres."""
    if resources.redis is None:

        def none(search_id: str):
            raise RuntimeError("No Redis: the stream polls.")

        return none  # type: ignore[return-value]
    return RedisChannel(resources.redis)


def get_stream_timings() -> StreamTimings:
    return StreamTimings()
