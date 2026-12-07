"""`source_snapshots` and the ingest job against a real Postgres. Skips without a database."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio
from lake_fixtures import RELEASE, SYDNEY, FakeBulkConnector, town
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from prospektor.db import create_engine, create_session_factory
from prospektor.lake import catalogue, jobs
from prospektor.lake.layout import Lake
from prospektor.lake.query import LakeReader
from prospektor.sources.base import Country
from prospektor.sources.errors import SourceError

Sessions = async_sessionmaker[AsyncSession]
OLD = "2026-08-19.0"
AU = [Country(code="AU")]


@pytest_asyncio.fixture
async def sessions(pk_migrated_database_url: str) -> AsyncIterator[Sessions]:
    engine = create_engine(pk_migrated_database_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE source_snapshots"))
    yield create_session_factory(engine)
    await engine.dispose()


async def snapshots(sessions: Sessions) -> dict[str, dict]:
    async with sessions() as session:
        rows = await session.execute(text("SELECT * FROM source_snapshots ORDER BY id"))
        return {row.release: dict(row._mapping) for row in rows}


def two_releases(new_rows: int = 110) -> FakeBulkConnector:
    records = [*town("overture", "AU", 100, release=OLD), *town("overture", "AU", new_rows)]
    return FakeBulkConnector("overture", records, releases=(RELEASE, OLD))


@pytest.mark.asyncio
async def test_an_ingest_is_recorded_and_the_release_becomes_active(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()

    counts = await jobs.ingest(sessions, connector, connector.release(OLD), AU, lake)

    assert counts == {"active": 1, "rows": 100, "countries": 1}
    row = (await snapshots(sessions))[OLD]
    assert (row["status"], row["row_count"], row["file_count"]) == ("active", 100, 1)
    assert row["storage_prefix"] == f"places/source=overture/release={OLD}/" and row["byte_size"] > 0
    assert row["stats"]["countries"] == {"AU": 100} and row["stats"]["with_phone"] == 100
    assert row["activated_at"] is not None and row["ingest_finished_at"] is not None and row["error"] is None
    async with sessions() as session:
        assert await catalogue.active_releases(session) == {"overture": OLD}


@pytest.mark.asyncio
async def test_a_new_release_is_promoted_and_the_old_one_retired_for_rollback(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()
    await jobs.ingest(sessions, connector, connector.release(OLD), AU, lake)

    assert (await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake))["active"] == 1

    rows = await snapshots(sessions)
    assert (rows[OLD]["status"], rows[RELEASE]["status"]) == ("retired", "active")
    assert rows[OLD]["delete_after"] - rows[OLD]["retired_at"] == timedelta(days=14)
    # Running it again changes nothing and reads nothing.
    reads = list(connector.reads)
    assert await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake) == {"skipped": 1}
    assert connector.reads == reads and (await snapshots(sessions))[RELEASE]["status"] == "active"


@pytest.mark.asyncio
async def test_a_release_that_fails_validation_leaves_the_previous_one_active(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases(new_rows=40)
    await jobs.ingest(sessions, connector, connector.release(OLD), AU, lake)

    counts = await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake)

    assert counts == {"failed": 1, "rows": 40, "countries": 1}
    rows = await snapshots(sessions)
    assert (rows[OLD]["status"], rows[RELEASE]["status"]) == ("active", "failed")
    assert rows[RELEASE]["error"] == f"rows changed by -60% against release {OLD}"
    assert rows[OLD]["retired_at"] is None and rows[RELEASE]["activated_at"] is None
    async with sessions() as session:
        pins = await catalogue.active_releases(session)
    assert pins == {"overture": OLD}
    assert len(LakeReader(lake).candidates(pins, SYDNEY, ["dental_clinic"])) == 100


@pytest.mark.asyncio
async def test_two_runs_of_the_same_ingest_at_once_write_and_promote_once(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()
    await jobs.ingest(sessions, connector, connector.release(OLD), AU, lake)
    connector.reads.clear()

    counts = await asyncio.gather(
        *(jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake) for _ in range(3))
    )

    assert sorted(count.get("active", 0) for count in counts) == [1, 1, 1]  # each run sees the release active
    assert connector.reads == ["AU"]  # the partition was read and written once
    rows = await snapshots(sessions)
    assert [(release, row["status"]) for release, row in rows.items()] == [(OLD, "retired"), (RELEASE, "active")]
    assert rows[RELEASE]["row_count"] == 110 and lake.manifest("overture", RELEASE, "AU").rows == 110


@pytest.mark.asyncio
async def test_two_releases_promoted_at_once_leave_exactly_one_active(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()

    await asyncio.gather(
        jobs.ingest(sessions, connector, connector.release(OLD), AU, lake),
        jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake),
    )

    rows = await snapshots(sessions)
    # Whichever finished last, the newer release is the active one and the older is kept retired.
    assert (rows[OLD]["status"], rows[RELEASE]["status"]) == ("retired", "active")


@pytest.mark.asyncio
async def test_an_interrupted_ingest_stays_ingesting_and_the_next_run_finishes_it(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()
    healthy = connector.records

    def down(*args):
        raise SourceError("upstream timed out", retry=True)

    connector.records = down
    with pytest.raises(SourceError):
        await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake)
    assert (await snapshots(sessions))[RELEASE]["status"] == "ingesting"

    connector.records = healthy
    assert (await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake))["active"] == 1


@pytest.mark.asyncio
async def test_an_ingest_that_cannot_be_retried_is_failed_and_can_be_started_again(sessions: Sessions, tmp_path) -> None:
    lake, connector = Lake(tmp_path), two_releases()
    healthy = connector.records

    def changed(*args):
        raise SourceError("a required column is missing", retry=False)

    connector.records = changed
    with pytest.raises(SourceError):
        await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake)
    row = (await snapshots(sessions))[RELEASE]
    assert (row["status"], row["error"]) == ("failed", "a required column is missing")

    connector.records = healthy
    assert (await jobs.ingest(sessions, connector, connector.release(RELEASE), AU, lake))["active"] == 1
    assert (await snapshots(sessions))[RELEASE]["error"] is None


@pytest.mark.asyncio
async def test_check_releases_names_only_releases_that_are_not_ingested_yet(sessions: Sessions, tmp_path) -> None:
    lake, known = Lake(tmp_path), two_releases()
    await jobs.ingest(sessions, known, known.release(RELEASE), AU, lake)
    fresh = FakeBulkConnector("foursquare_os", [], releases=("2026-09-15", "2026-08-11"))
    broken = FakeBulkConnector("alltheplaces", [])

    def unreachable():
        raise SourceError("listing down")

    broken.list_releases = unreachable

    found = await jobs.check_releases(sessions, [known, fresh, broken])

    assert [(source, release.id) for source, release in found] == [("foursquare_os", "2026-09-15")]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [True, False])
async def test_a_refresh_takes_up_the_release_an_earlier_run_left_unfinished(
    sessions: Sessions, tmp_path, retry: bool
) -> None:
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("foursquare_os", town("foursquare_os", "AU", 4))
    healthy = connector.records

    def down(*args):
        raise SourceError("no token", retry=retry)

    connector.records = down
    assert (await jobs.refresh(sessions, [connector], AU, lake))["failed"] == 1
    assert (await snapshots(sessions))[RELEASE]["status"] == ("ingesting" if retry else "failed")

    connector.records = healthy
    assert (await jobs.refresh(sessions, [connector], AU, lake))["ingested"] == 1
    assert (await snapshots(sessions))[RELEASE]["status"] == "active"


@pytest.mark.asyncio
async def test_the_catalogue_refuses_a_source_that_is_not_a_bulk_source(sessions: Sessions, tmp_path) -> None:
    connector = FakeBulkConnector("overture", [])
    async with sessions() as session:
        with pytest.raises(IntegrityError):
            await catalogue.begin_ingest(session, "google_places", connector.release(RELEASE), "places/x/")


@pytest.mark.asyncio
async def test_a_refresh_ingests_what_is_new_and_one_failing_source_does_not_stop_the_other(sessions: Sessions, tmp_path) -> None:
    lake = Lake(tmp_path)
    good = FakeBulkConnector("alltheplaces", town("alltheplaces", "AU", 4))
    broken = FakeBulkConnector("foursquare_os", town("foursquare_os", "AU", 4))

    def refused(*args):
        raise SourceError("no token", retry=False)

    broken.records = refused

    first = await jobs.refresh(sessions, [good, broken], AU, lake)
    again = await jobs.refresh(sessions, [good], AU, lake)

    assert (first["checked"], first["ingested"], first["failed"]) == (2, 1, 1)
    assert again == {"checked": 1, "ingested": 0, "refused": 0, "failed": 0}
    async with sessions() as session:
        assert (await catalogue.active_releases(session)).get("alltheplaces") == RELEASE
    assert lake.release_info("alltheplaces", RELEASE) is not None and lake.release_info("foursquare_os", RELEASE) is None


@pytest.mark.asyncio
async def test_a_source_that_fails_outside_the_connector_does_not_fail_the_refresh(sessions: Sessions, tmp_path) -> None:
    """A sort out of memory is no SourceError, and must not fail the whole job, which the clock would put back a minute later."""
    lake = Lake(tmp_path)
    good = FakeBulkConnector("alltheplaces", town("alltheplaces", "AU", 4))
    broken = FakeBulkConnector("foursquare_os", town("foursquare_os", "AU", 4))

    def out_of_memory(*args):
        raise MemoryError("the sort")

    broken.records = out_of_memory

    counts = await jobs.refresh(sessions, [broken, good], AU, lake)

    assert (counts["ingested"], counts["failed"]) == (1, 1)
    async with sessions() as session:
        assert "foursquare_os" not in await catalogue.settled_releases(session, "foursquare_os")
