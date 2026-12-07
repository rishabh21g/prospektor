"""The source-refresh jobs the scheduler runs as `refresh_sources`."""

import asyncio
import logging
from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.lake import catalogue
from prospektor.lake.ingest import ingest_release
from prospektor.lake.layout import Lake
from prospektor.lake.locks import Lock
from prospektor.sources.base import BulkConnector, Country, Release
from prospektor.sources.errors import SourceError
from prospektor.taxonomy.tree import load

logger = logging.getLogger(__name__)

Counts = dict[str, int]
Sessions = async_sessionmaker[AsyncSession]
# Catalogues are separate services, so they are asked together, a few at a time.
CHECK_CONCURRENCY = 4


async def check_releases(sessions: Sessions, connectors: Iterable[BulkConnector]) -> list[tuple[str, Release]]:
    """The newest release of each source that is not ingested yet: what `ingest` should be sent.

    That is a release the catalogue has never seen, and one whose ingest was interrupted or failed,
    which would otherwise wait for the source's next release. A source whose release listing fails
    is skipped; its active release keeps serving.
    """
    gate = asyncio.Semaphore(CHECK_CONCURRENCY)

    async def newest(connector: BulkConnector) -> tuple[str, Release] | None:
        source = connector.spec.name
        async with gate:
            try:
                releases = await asyncio.to_thread(connector.list_releases)
            except SourceError as error:
                logger.warning("release check failed for %s: %s", source, error)
                return None
        async with sessions() as session:
            settled = await catalogue.settled_releases(session, source)
        return (source, releases[0]) if releases and releases[0].id not in settled else None

    found = await asyncio.gather(*(newest(connector) for connector in connectors))
    return [new for new in found if new is not None]


async def ingest(
    sessions: Sessions,
    connector: BulkConnector,
    release: Release,
    countries: list[Country],
    lake: Lake,
    *,
    lock: Lock | None = None,
    min_free_bytes: int = 0,
) -> Counts:
    """Ingest one release and record what became of it: `active`, or `failed` with the previous one left active.

    Idempotent, and safe to run twice at once: partitions are written once and the status changes once.
    An ingest that stops on a retryable error stays `ingesting`, and the next run takes it up.
    """
    source = connector.spec.name
    async with sessions() as session, session.begin():
        if not await catalogue.begin_ingest(session, source, release, lake.storage_prefix(source, release.id)):
            return {"skipped": 1}
        previous_release = (await catalogue.active_releases(session)).get(source)
    previous = lake.release_info(source, previous_release) if previous_release else None
    try:
        outcome = await asyncio.to_thread(
            ingest_release,
            connector,
            release,
            countries,
            lake,
            taxonomy_version=load().version,
            previous=previous,
            lock=lock,
            min_free_bytes=min_free_bytes,
        )
    except SourceError as error:
        if not error.retry:
            async with sessions() as session, session.begin():
                await catalogue.record_failure(session, source, release.id, str(error))
        raise
    async with sessions() as session, session.begin():
        status = await catalogue.record_outcome(session, outcome)
    return {status: 1, "rows": outcome.rows, "countries": len(outcome.countries)}


async def refresh(
    sessions: Sessions,
    connectors: list[BulkConnector],
    countries: list[Country],
    lake: Lake,
    *,
    lock: Lock | None = None,
    min_free_bytes: int = 0,
) -> Counts:
    """Ingest the newest release of each source, unless it is already ingested. One source's failure,
    of any kind, does not stop the others: its previous release stays active and the next run tries again."""
    counts = {"checked": len(connectors), "ingested": 0, "refused": 0, "failed": 0}
    by_name = {connector.spec.name: connector for connector in connectors}
    for source, release in await check_releases(sessions, connectors):
        try:
            outcome = await ingest(
                sessions, by_name[source], release, countries, lake, lock=lock, min_free_bytes=min_free_bytes
            )
        except SourceError as error:
            logger.warning("ingest of %s %s failed: %s", source, release.id, error)
            counts["failed"] += 1
            continue
        except Exception:
            # A sort out of memory or a full disk is not a SourceError; the release stays `ingesting`.
            logger.exception("ingest of %s %s failed", source, release.id)
            counts["failed"] += 1
            continue
        counts["ingested" if outcome.get("active") else "refused"] += 1
        logger.info("ingest of %s %s: %s", source, release.id, outcome)
    return counts
