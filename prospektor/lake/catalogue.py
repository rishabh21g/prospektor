"""The lake's catalogue: `source_snapshots` rows and their status changes.

Each function takes a session and changes rows inside the caller's transaction.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db.models import SourceSnapshot
from prospektor.lake.ingest import IngestOutcome
from prospektor.lake.schema import SCHEMA_VERSION
from prospektor.sources.base import Release

# How long a retired release is kept for rollback before it may be deleted.
RETIRED_FOR = timedelta(days=14)

_SNAPSHOTS = SourceSnapshot.__table__


def _published(release: Release) -> datetime:
    return datetime.combine(release.published_on, datetime.min.time(), tzinfo=UTC)


async def _lock_source(session: AsyncSession, source: str) -> None:
    """One status change per source at a time, until the transaction ends."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": f"lake:{source}"})


async def begin_ingest(session: AsyncSession, source: str, release: Release, storage_prefix: str) -> bool:
    """Record the release as `ingesting`. False when it needs no ingest: it is active, retired or deleted.

    A release already `ingesting` (a crashed or a concurrent run) or `failed` is taken up again.
    """
    await _lock_source(session, source)
    await session.execute(
        insert(_SNAPSHOTS)
        .values(
            source=source,
            release=release.id,
            status="ingesting",
            storage_prefix=storage_prefix,
            schema_version=SCHEMA_VERSION,
            upstream_published_at=_published(release),
        )
        .on_conflict_do_nothing(index_elements=["source", "release"])
    )
    row = (_SNAPSHOTS.c.source == source) & (_SNAPSHOTS.c.release == release.id)
    status = (await session.execute(select(_SNAPSHOTS.c.status).where(row))).scalar_one()
    if status == "failed":
        await session.execute(
            update(_SNAPSHOTS).where(row).values(status="ingesting", error=None, ingest_started_at=func.now())
        )
    return status in ("ingesting", "failed")


async def record_outcome(session: AsyncSession, outcome: IngestOutcome, now: datetime | None = None) -> str:
    """Promote a usable release and retire the one it replaces, or mark it failed, in this one transaction.

    A failed release changes nothing else: the previous release stays active. Returns the row's status.
    """
    now = now or datetime.now(UTC)
    await _lock_source(session, outcome.source)
    row = (_SNAPSHOTS.c.source == outcome.source) & (_SNAPSHOTS.c.release == outcome.release)
    current = (
        await session.execute(select(_SNAPSHOTS.c.status, _SNAPSHOTS.c.upstream_published_at).where(row))
    ).one()
    if current.status != "ingesting":
        return current.status  # a concurrent run of the same ingest recorded it first
    measured = {
        "row_count": outcome.rows,
        "byte_size": outcome.bytes,
        "file_count": outcome.files,
        "stats": {"countries": outcome.countries, **outcome.stats.model_dump(exclude={"unmapped_categories"})},
        "ingest_finished_at": now,
    }
    if not outcome.usable:
        await session.execute(
            update(_SNAPSHOTS).where(row).values(status="failed", error="; ".join(outcome.reasons)[:2000], **measured)
        )
        return "failed"
    active = (_SNAPSHOTS.c.source == outcome.source) & (_SNAPSHOTS.c.status == "active")
    newer = (await session.execute(select(_SNAPSHOTS.c.upstream_published_at).where(active))).scalar_one_or_none()
    retired = {"status": "retired", "retired_at": now, "delete_after": now + RETIRED_FOR}
    if newer is not None and current.upstream_published_at is not None and newer > current.upstream_published_at:
        # An older release that finished late never replaces a newer one.
        await session.execute(update(_SNAPSHOTS).where(row).values(**retired, **measured))
        return "retired"
    await session.execute(update(_SNAPSHOTS).where(active).values(**retired))
    await session.execute(update(_SNAPSHOTS).where(row).values(status="active", activated_at=now, **measured))
    return "active"


async def record_failure(session: AsyncSession, source: str, release: str, error: str) -> None:
    """An ingest that cannot be resumed. The previous release stays active."""
    row = (_SNAPSHOTS.c.source == source) & (_SNAPSHOTS.c.release == release) & (_SNAPSHOTS.c.status == "ingesting")
    await session.execute(
        update(_SNAPSHOTS).where(row).values(status="failed", error=error[:2000], ingest_finished_at=func.now())
    )


async def active_releases(session: AsyncSession) -> dict[str, str]:
    """source -> the release a new search pins."""
    rows = await session.execute(
        select(_SNAPSHOTS.c.source, _SNAPSHOTS.c.release).where(_SNAPSHOTS.c.status == "active")
    )
    return {source: release for source, release in rows}


async def settled_releases(session: AsyncSession, source: str) -> set[str]:
    """Releases that need no ingest. One left `ingesting` or `failed` is not settled: `begin_ingest` takes it up."""
    settled = _SNAPSHOTS.c.status.notin_(("ingesting", "failed"))
    rows = await session.execute(select(_SNAPSHOTS.c.release).where(_SNAPSHOTS.c.source == source, settled))
    return set(rows.scalars())
