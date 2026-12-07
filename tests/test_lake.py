"""The places lake on local disk: ingest, validation, concurrent writers, queries, and local-mode extracts."""

import gzip
import json
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest
from lake_fixtures import CENTRES, RELEASE, FakeBulkConnector, fixture_lake, record, town

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial, unique_partial
from prospektor.core.models import BBox
from prospektor.lake import local, writer
from prospektor.lake.ingest import _ingesting as ingesting
from prospektor.lake.ingest import ingest_partition, ingest_release
from prospektor.lake.layout import LAKE_ENV, Lake
from prospektor.lake.locks import FileLocks, no_lock
from prospektor.lake.query import LakeReader
from prospektor.lake.schema import CELL_DEG, SCHEMA_VERSION, cell_of, cells_near, from_row, to_row, zkey
from prospektor.sources.base import Country
from prospektor.sources.errors import OrgScopedData, SourceError, SourceUnavailable
from prospektor.sources.record import LegalEntity

PINS = {"overture": RELEASE, "foursquare_os": RELEASE}
SYDNEY = BBox(west=151.0, south=-34.0, east=151.6, north=-33.6)
DENTAL = ["dental_clinic"]
COUNTRIES = [Country(code=code) for code in CENTRES]


def ingest(connector, lake, release=RELEASE, countries=COUNTRIES, **options):
    options.setdefault("taxonomy_version", "test")
    return ingest_release(connector, connector.release(release), countries, lake, **options)


def partial_files(lake: Lake) -> list[str]:
    return sorted(str(path) for path in lake.root.rglob("*.partial*"))


# Schema


def test_a_record_survives_the_lake_unchanged():
    full = record(
        "alltheplaces", "a1", "Specsavers", phones=("+61255500001",), websites=("https://clearview-optical.com/bondi",),
        emails=("bondi@clearview-optical.com",), brand="Specsavers", brand_wikidata="Q1", branch="Bondi",
        source_dataset="specsavers_au", source_ref="101", upstreams=["x"], confidence=None,
        legal=LegalEntity(scheme="gb_crn", id="123", industry_codes=["sic2007:86230"]),
    )  # fmt: skip
    bare = record("overture", "o1", "No Pin", lat=None, lng=None, postcode=None)
    for original in (full, bare):
        row = json.loads(json.dumps(to_row(original)))
        assert from_row({name: row[name] for name in row}) == original
    assert to_row(full)["domain"] == "clearview-optical.com" and to_row(full)["phone_values"] == ["+61255500001"]
    assert to_row(bare)["zkey"] is None and to_row(bare)["geometry"] is None


def test_the_sort_key_keeps_neighbours_together():
    assert zkey(-33.87, 151.21) == zkey(-33.8701, 151.2101)
    assert abs(zkey(-33.87, 151.21) - zkey(-33.88, 151.22)) < abs(zkey(-33.87, 151.21) - zkey(51.5, -0.13))
    assert 0 <= zkey(-90, -180) < zkey(90, 180) <= 2**32 - 1


@pytest.mark.parametrize("lat", [-33.87, 0.001, 51.51, 64.15])
def test_cells_near_cover_everything_within_the_dedupe_distance(lat):
    lng = 151.2101
    near = cells_near(lat, lng)
    for d_lat in (-CELL_DEG, 0, CELL_DEG):
        for d_lng in (-0.004, 0, 0.004):  # 250 m of longitude is under 0.004 degrees up to 55 degrees north
            assert cell_of(lat + d_lat * 0.99, lng + d_lng * 0.6) in near


# Ingest


def test_ingest_writes_the_layout_the_brief_names(tmp_path):
    lake, _ = fixture_lake(tmp_path)
    partition = tmp_path / "places" / "source=overture" / f"release={RELEASE}" / "country=AU"
    assert sorted(path.name for path in partition.iterdir()) == ["_manifest.json", "part-00000.parquet"]
    manifest = lake.manifest("overture", RELEASE, "AU")
    assert (manifest.rows, manifest.complete, manifest.schema_version) == (30, True, SCHEMA_VERSION)
    assert manifest.stats.with_phone == 30 and manifest.files[0].bbox.west >= 151.2
    info = lake.release_info("overture", RELEASE)
    assert info.countries == {"AU": 30, "GB": 30, "NZ": 30} and info.rows == 90 and info.files == 3
    assert lake.storage_prefix("overture", RELEASE) == f"places/source=overture/release={RELEASE}/"
    assert not lake.staging_dir("overture", RELEASE).exists() and partial_files(lake) == []


def test_files_are_sorted_by_the_spatial_key_and_readable_as_geoparquet(tmp_path):
    lake = Lake(tmp_path)
    unpinned = record("overture", "no-pin", "No Pin", lat=None, lng=None)
    connector = FakeBulkConnector("overture", [unpinned, *town("overture", "AU", 120)])
    outcome = ingest(connector, lake, countries=[Country(code="AU")], rows_per_file=50, row_group_rows=2048)
    manifest = lake.manifest("overture", RELEASE, "AU")
    assert (outcome.files, [entry.rows for entry in manifest.files]) == (3, [50, 50, 21])
    directory = lake.partition_dir("overture", RELEASE, "AU")
    keys = [
        key
        for entry in manifest.files
        for (key,) in duckdb.execute(f"SELECT zkey FROM read_parquet('{directory / entry.name}')").fetchall()
    ]
    assert keys[-1] is None and keys[:-1] == sorted(keys[:-1])  # rows without coordinates sort last
    assert manifest.files[0].zkey_max <= manifest.files[1].zkey_min
    geo = duckdb.execute(f"SELECT decode(value) FROM parquet_kv_metadata('{directory / 'part-00000.parquet'}') WHERE key = 'geo'")
    assert json.loads(geo.fetchone()[0])["primary_column"] == "geometry"


def test_org_scoped_data_never_reaches_the_lake(tmp_path):
    lake = Lake(tmp_path)
    leaked = FakeBulkConnector("overture", [record("google_places", "g1", "Customer's Dentist", data_scope="org")])
    with pytest.raises(OrgScopedData):
        ingest(leaked, lake, countries=[Country(code="AU")])
    org_source = FakeBulkConnector("overture", [])
    org_source.spec = org_source.spec.model_copy(update={"data_scope": "org"})
    with pytest.raises(OrgScopedData):
        ingest(org_source, lake, countries=[Country(code="AU")])
    with pytest.raises(OrgScopedData):
        local.extract_bbox(leaked, leaked.release(RELEASE), SYDNEY, lake, taxonomy_version="test")
    assert lake.countries("overture", RELEASE) == [] and partial_files(lake) == []


def killed_partial(path):
    """What a writer of `path` leaves when its process is killed: the partial and a mark nobody holds."""
    partial, alive = claim_partial(path)
    alive.close()
    return partial


def test_what_a_killed_writer_left_is_cleared_and_what_a_living_one_writes_is_not(tmp_path):
    target = tmp_path / "country=US"
    dead_dir, dead_file = killed_partial(target), killed_partial(target)
    (dead_dir / "staged").mkdir(parents=True)
    dead_file.write_text("half")
    dead_file.with_name(f"{dead_file.name}.tmp").mkdir()
    living, alive = claim_partial(target)
    living.write_text("being written")
    unclaimed = unique_partial(target)
    kept = [target, tmp_path / "country=GB", unclaimed, killed_partial(tmp_path / "country=USA")]
    for path in kept:
        path.write_text("kept")

    clear_dead_partials(tmp_path, "country=US.")

    assert not dead_dir.exists() and not dead_file.exists() and living.read_text() == "being written"
    assert all(path.exists() for path in kept) and len(list(tmp_path.iterdir())) == 7
    release_partial(alive)
    clear_dead_partials(tmp_path, "country=")
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(path.name for path in [*kept[:3], living])


def test_an_ingest_deletes_the_scratch_of_a_run_that_was_killed(tmp_path):
    """A killed run never reaches its `finally`: on production each one left tens of GB until the disk was full."""
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 5))
    staging = lake.staging_dir("overture", RELEASE)
    killed = killed_partial(staging / "country=AU") / "staged" / "AU.ndjson.gz"
    older = lake.staging_dir("overture", "2026-01-01.0") / "work" / "download.parquet"
    seen = []
    for path in (killed, older):
        path.parent.mkdir(parents=True)
        path.write_text("left behind")

    def reading(release, scope, work_dir, dropped, read=connector.records):
        seen.extend(path for path in (killed, older) if path.exists())
        return read(release, scope, work_dir, dropped)

    connector.records = reading
    ingest(connector, lake, countries=[Country(code="AU")])

    assert seen == [] and lake.manifest("overture", RELEASE, "AU").rows == 5
    assert list((tmp_path / "staging" / "ingest" / "overture").iterdir()) == []


def test_an_ingest_leaves_the_scratch_of_another_release_still_being_ingested(tmp_path):
    """Two releases ingested at once: the newer one deleted the older one's sort from under it."""
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 5))
    older = lake.staging_dir("overture", "2026-01-01.0") / "work" / "download.parquet"
    older.parent.mkdir(parents=True)
    older.write_text("being written")

    with ingesting(lake, "overture", "2026-01-01.0"):
        ingest(connector, lake, countries=[Country(code="AU")])
        assert older.exists()
    ingest(connector, lake, countries=[Country(code="AU")])
    assert not older.exists()


def test_a_bounding_box_extract_deletes_the_scratch_of_a_run_that_was_killed(tmp_path):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 5))
    killed = killed_partial(lake.staging_dir("overture", RELEASE) / "bbox=0123456789abcdef") / "staged" / "AU.ndjson.gz"
    killed.parent.mkdir(parents=True)
    killed.write_text("left behind")

    local.extract_bbox(connector, connector.release(RELEASE), SYDNEY, lake, taxonomy_version="test")

    assert partial_files(lake) == [] and lake.manifest("overture", RELEASE, "AU").rows == 5


def test_rows_are_staged_compressed(tmp_path):
    staged = writer.stage(town("overture", "AU", 5), tmp_path)["AU"]
    assert staged.path.name == "AU.ndjson.gz"
    with gzip.open(staged.path, "rt", encoding="utf-8") as handle:
        assert len([json.loads(line) for line in handle]) == 5


def test_an_ingest_does_not_start_on_a_disk_that_is_nearly_full(tmp_path, monkeypatch):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 5))
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=5 << 30))

    with pytest.raises(SourceError, match="5120 MB free") as refused:
        ingest(connector, lake, countries=[Country(code="AU")], min_free_bytes=10 << 30)
    assert refused.value.retry and connector.reads == [] and partial_files(lake) == []

    assert ingest(connector, lake, countries=[Country(code="AU")], min_free_bytes=5 << 30).usable


def test_a_restarted_ingest_skips_the_partitions_already_written(tmp_path):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", [r for country in CENTRES for r in town("overture", country, 5)])

    class Crash(Exception):
        pass

    def crashing(release, scope, work_dir, dropped, read=connector.records):
        if scope.code == "NZ":
            raise Crash
        return read(release, scope, work_dir, dropped)

    connector.records = crashing
    with pytest.raises(Crash):
        ingest(connector, lake, workers=1)
    assert lake.countries("overture", RELEASE) == ["AU", "GB"]
    assert lake.release_info("overture", RELEASE) is None and partial_files(lake) == []

    del connector.records
    outcome = ingest(connector, lake, workers=1)

    assert outcome.usable and outcome.countries == {"AU": 5, "NZ": 5, "GB": 5}
    assert connector.reads == ["AU", "GB", "NZ"]  # AU and GB once, before the restart; never again


@pytest.mark.parametrize("lock", ["files", "none"])
def test_two_ingests_of_the_same_release_at_once_write_each_partition_once(tmp_path, lock):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", [r for country in CENTRES for r in town("overture", country, 40)])
    locks = FileLocks(tmp_path / "locks") if lock == "files" else no_lock
    start = threading.Barrier(2)

    def run(_):
        start.wait()
        return ingest(connector, lake, lock=locks)

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(run, range(2)))

    assert all(outcome.usable and outcome.rows == 120 for outcome in outcomes)
    if lock == "files":
        assert sorted(connector.reads) == ["AU", "GB", "NZ"]  # the second ingest waited, then skipped
    for country in CENTRES:
        manifest = lake.manifest("overture", RELEASE, country)
        directory = lake.partition_dir("overture", RELEASE, country)
        assert sorted(path.name for path in directory.iterdir()) == ["_manifest.json", "part-00000.parquet"]
        rows = duckdb.execute(f"SELECT count(*), count(DISTINCT source_record_id) FROM read_parquet('{directory}/*.parquet')")
        assert rows.fetchone() == (40, 40) and manifest.rows == 40
    assert partial_files(lake) == []
    assert len(LakeReader(lake).candidates({"overture": RELEASE}, SYDNEY, DENTAL)) == 40


def test_two_ingests_overlap_on_one_partition_and_only_one_installs_it(tmp_path):
    """Without a lock both build the partition; the rename decides, and the loser leaves nothing behind."""
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 10))
    connector.gate = threading.Event()

    def run(_):
        return ingest_partition(
            connector, connector.release(RELEASE), Country(code="AU"), lake, taxonomy_version="test", lock=no_lock
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(run, n) for n in range(2)]
        while len(connector.reads) < 2:  # both are inside the read before either may finish
            threading.Event().wait(0.005)
        connector.gate.set()
        manifests = [future.result() for future in futures]

    assert manifests[0] == manifests[1] and manifests[0].rows == 10
    assert sorted(p.name for p in lake.partition_dir("overture", RELEASE, "AU").iterdir()) == [
        "_manifest.json", "part-00000.parquet",
    ]  # fmt: skip
    assert partial_files(lake) == []


# Validation


def test_a_release_that_fails_validation_is_not_marked_usable_and_the_previous_one_stays(tmp_path):
    lake = Lake(tmp_path)
    old, new = "2026-08-19.0", RELEASE
    connector = FakeBulkConnector(
        "overture",
        [*town("overture", "AU", 100, release=old), *town("overture", "AU", 40, release=new)],
        releases=(new, old),
    )
    first = ingest(connector, lake, release=old, countries=[Country(code="AU")])
    assert first.usable

    second = ingest(connector, lake, release=new, countries=[Country(code="AU")], previous=lake.release_info("overture", old))

    assert second.reasons == [f"rows changed by -60% against release {old}"]
    assert lake.release_info("overture", new) is None  # written, but not usable
    assert lake.release_info("overture", old).rows == 100
    assert len(LakeReader(lake).candidates({"overture": old}, SYDNEY, DENTAL)) == 100


def test_validation_names_a_big_country_that_lost_half_its_rows_and_the_connectors_own_reasons(tmp_path, monkeypatch):
    monkeypatch.setattr("prospektor.lake.ingest.BIG_COUNTRY_ROWS", 50)
    lake = Lake(tmp_path)
    old = [*town("overture", "AU", 100, release="2026-08-19.0"), *town("overture", "NZ", 60, release="2026-08-19.0")]
    new = [*town("overture", "AU", 120), *town("overture", "NZ", 20)]
    connector = FakeBulkConnector("overture", [*old, *new], releases=(RELEASE, "2026-08-19.0"))
    two = [Country(code="AU"), Country(code="NZ")]
    ingest(connector, lake, release="2026-08-19.0", countries=two)
    connector.problems = ["a required column is missing"]

    outcome = ingest(connector, lake, countries=two, previous=lake.release_info("overture", "2026-08-19.0"))

    assert outcome.reasons == ["NZ fell from 60 rows to 20", "a required column is missing"]


def test_validation_catches_a_file_that_no_longer_matches_its_manifest(tmp_path):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 5))
    ingest_partition(connector, connector.release(RELEASE), Country(code="AU"), lake, taxonomy_version="test")
    part = lake.partition_dir("overture", RELEASE, "AU") / "part-00000.parquet"
    part.write_bytes(part.read_bytes()[:-8])

    outcome = ingest(connector, lake, countries=[Country(code="AU")])

    assert outcome.reasons == ["AU/part-00000.parquet does not match its manifest"]
    assert lake.release_info("overture", RELEASE) is None


# Queries


def test_candidates_come_from_every_pinned_source_inside_the_box_only(tmp_path):
    lake, _ = fixture_lake(tmp_path)
    reader = LakeReader(lake)
    found = reader.candidates(PINS, SYDNEY, DENTAL)
    assert len(found) == 60 and {r.address.country for r in found} == {"AU"}
    assert {r.source for r in found} == {"overture", "foursquare_os"}
    assert len(reader.candidates({"overture": RELEASE}, SYDNEY, DENTAL)) == 30
    assert reader.count(PINS, SYDNEY, DENTAL) == {"overture": 30, "foursquare_os": 30}
    assert reader.candidates(PINS, SYDNEY, ["plumbing"]) == []
    assert len(reader.files(PINS, SYDNEY)) == 2  # the manifests name the two files that matter, of six
    assert reader.candidates(PINS, BBox(west=10, south=10, east=11, north=11), DENTAL) == []


def test_candidates_leave_out_closed_nameless_and_register_records(tmp_path):
    lake = Lake(tmp_path)
    records = [
        record("overture", "open", "Open Dental"),
        record("overture", "closed", "Closed Dental", operating_status="permanently_closed"),
        record("overture", "paused", "Paused Dental", operating_status="temporarily_closed"),
        record("overture", "register", "Dental Ltd", record_kind="legal_unit"),
        record("overture", "other", "A Plumber", categories=("plumbing",)),
    ]
    ingest(FakeBulkConnector("overture", records), lake, countries=[Country(code="AU")])
    found = LakeReader(lake).candidates({"overture": RELEASE}, SYDNEY, DENTAL)
    assert sorted(r.source_record_id for r in found) == ["open", "paused"]


def test_a_search_reads_only_the_release_it_pinned(tmp_path):
    lake = Lake(tmp_path)
    old = "2026-08-19.0"
    connector = FakeBulkConnector(
        "overture", [*town("overture", "AU", 3, release=old), *town("overture", "AU", 5)], releases=(RELEASE, old)
    )
    for release in (old, RELEASE):
        ingest(connector, lake, release=release, countries=[Country(code="AU")])
    reader = LakeReader(lake)
    assert len(reader.candidates({"overture": old}, SYDNEY, DENTAL)) == 3
    assert len(reader.candidates({"overture": RELEASE}, SYDNEY, DENTAL)) == 5
    with pytest.raises(SourceUnavailable):
        reader.candidates({"overture": "2026-01-01.0"}, SYDNEY, DENTAL)


def test_companions_share_a_cell_a_domain_or_a_phone_with_a_candidate(tmp_path):
    lake = Lake(tmp_path)
    records = [
        record("overture", "dentist", "Smile Dental", phones=("+61290000001",), websites=("http://smile-dental.com",)),
        record("overture", "next-door", "Corner Cafe", categories=("cafe",), lat=-33.8701),
        record("overture", "far-same-phone", "Smile HQ", categories=("cafe",), lat=-33.95, phones=("+61290000001",)),
        record("overture", "far-same-site", "Smile Group", categories=("cafe",), lat=-33.75, websites=("http://smile-dental.com/x",)),
        record("overture", "far-unrelated", "Elsewhere Cafe", categories=("cafe",), lat=-33.95, lng=151.3),
    ]  # fmt: skip
    ingest(FakeBulkConnector("overture", records), lake, countries=[Country(code="AU")])
    reader = LakeReader(lake)
    pins = {"overture": RELEASE}
    candidates = reader.candidates(pins, SYDNEY, DENTAL)
    found = reader.companions(pins, SYDNEY, candidates)
    assert sorted(r.source_record_id for r in found) == ["far-same-phone", "far-same-site", "next-door"]
    assert reader.companions(pins, SYDNEY, []) == []


def test_place_postcodes_need_three_places_per_locality(tmp_path):
    lake = Lake(tmp_path)
    records = [record("overture", f"b{n}", f"Bondi {n}", postcode="2026") for n in range(2)]
    records += [record("overture", "b2", "Bondi 2", postcode="2027"), record("overture", "lone", "Lone", postcode="2999")]
    for item, locality in zip(records, ["Bondi Beach", "Bondi Beach", "bondi-beach", "Typo"], strict=True):
        item.address.locality = locality
    ingest(FakeBulkConnector("overture", records), lake, countries=[Country(code="AU")])
    assert LakeReader(lake).place_postcodes({"overture": RELEASE}, SYDNEY) == {"bondibeach": {"2026", "2027"}}


def test_the_reader_is_memory_limited_and_writes_nothing(tmp_path, monkeypatch):
    lake, _ = fixture_lake(tmp_path, per_country=5)
    before = sorted((str(path), path.stat().st_mtime_ns) for path in tmp_path.rglob("*"))
    monkeypatch.setenv("PROSPEKTOR_DUCKDB_MEMORY_LIMIT", "64MB")
    reader = LakeReader(lake)
    limit = reader._connect().execute("SELECT current_setting('memory_limit'), current_setting('threads')").fetchone()
    assert limit[0].startswith("61") and limit[1] == 2  # 64 MB, as DuckDB reports it in MiB
    reader.companions(PINS, SYDNEY, reader.candidates(PINS, SYDNEY, DENTAL))
    assert sorted((str(path), path.stat().st_mtime_ns) for path in tmp_path.rglob("*")) == before


def test_names_that_reach_a_path_or_a_query_are_checked(tmp_path):
    lake = Lake(tmp_path)
    for bad in [("../etc", RELEASE, "AU"), ("overture", "x'; DROP", "AU"), ("overture", RELEASE, "au")]:
        with pytest.raises(ValueError):
            lake.partition_dir(*bad)


def test_the_lake_root_is_a_local_directory_for_now(tmp_path, monkeypatch):
    monkeypatch.setenv(LAKE_ENV, str(tmp_path))
    assert Lake.from_env().root == tmp_path
    monkeypatch.setenv(LAKE_ENV, "s3://bucket/places")
    with pytest.raises(NotImplementedError):
        Lake.from_env()
    assert Lake.local(tmp_path).root == tmp_path / "lake"


# Local mode's bounding-box extract


def test_a_region_is_extracted_once_and_reused(tmp_path):
    lake = Lake.local(tmp_path)
    connector = FakeBulkConnector("overture", [*town("overture", "AU", 12), *town("overture", "NZ", 4)])
    release = connector.release(RELEASE)
    assert not local.is_extracted(lake, "overture", RELEASE, SYDNEY)

    for _ in range(2):
        local.extract_bbox(connector, release, SYDNEY, lake, taxonomy_version="test")

    assert connector.reads == ["bbox"] and local.is_extracted(lake, "overture", RELEASE, SYDNEY)
    inner = BBox(west=151.1, south=-33.9, east=151.3, north=-33.8)
    assert local.is_extracted(lake, "overture", RELEASE, inner)  # a box inside an extracted one needs no download
    assert not local.is_extracted(lake, "overture", "2026-10-22.0", SYDNEY)
    manifest = lake.manifest("overture", RELEASE, "AU")
    assert (manifest.complete, manifest.rows, manifest.extracts) == (False, 12, [SYDNEY])
    assert lake.countries("overture", RELEASE) == ["AU"]
    assert len(LakeReader(lake).candidates({"overture": RELEASE}, SYDNEY, DENTAL)) == 12


def test_overlapping_extracts_do_not_return_a_place_twice(tmp_path):
    lake = Lake.local(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 12))
    wider = BBox(west=150.9, south=-34.1, east=151.7, north=-33.5)
    for box in (SYDNEY, wider):
        local.extract_bbox(connector, connector.release(RELEASE), box, lake, taxonomy_version="test")
    manifest = lake.manifest("overture", RELEASE, "AU")
    assert (manifest.rows, len(manifest.files), manifest.extracts) == (24, 2, [SYDNEY, wider])
    reader = LakeReader(lake)
    assert len(reader.candidates({"overture": RELEASE}, wider, DENTAL)) == 12
    assert reader.count({"overture": RELEASE}, wider, DENTAL) == {"overture": 12}


def test_an_empty_region_is_remembered_as_extracted(tmp_path):
    lake = Lake.local(tmp_path)
    connector = FakeBulkConnector("overture", [])
    nowhere = BBox(west=0, south=0, east=1, north=1)
    for _ in range(2):
        local.extract_bbox(connector, connector.release(RELEASE), nowhere, lake, taxonomy_version="test")
    assert connector.reads == ["bbox"] and local.is_extracted(lake, "overture", RELEASE, nowhere)


def test_two_searches_of_a_new_region_download_it_once(tmp_path):
    """The race a bare `.partial` file has: both searches extract. Here the second waits and finds it done."""
    lake = Lake.local(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 12))
    connector.gate = threading.Event()
    release = connector.release(RELEASE)

    def search(_):
        local.extract_bbox(connector, release, SYDNEY, lake, taxonomy_version="test")
        return len(LakeReader(lake).candidates({"overture": RELEASE}, SYDNEY, DENTAL))

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(search, n) for n in range(2)]
        while not connector.reads:
            threading.Event().wait(0.005)
        threading.Event().wait(0.05)  # the second search is now waiting on the lock
        connector.gate.set()
        counts = [future.result() for future in futures]

    assert counts == [12, 12] and connector.reads == ["bbox"]
    assert lake.manifest("overture", RELEASE, "AU").rows == 12 and partial_files(lake) == []


def test_a_whole_country_replaces_the_boxes_extracted_before_it(tmp_path):
    lake = Lake(tmp_path)
    connector = FakeBulkConnector("overture", town("overture", "AU", 12))
    local.extract_bbox(connector, connector.release(RELEASE), SYDNEY, lake, taxonomy_version="test")
    ingest(connector, lake, countries=[Country(code="AU")])
    manifest = lake.manifest("overture", RELEASE, "AU")
    assert (manifest.complete, manifest.rows, [entry.name for entry in manifest.files]) == (True, 12, ["part-00000.parquet"])


def test_staging_never_writes_a_country_it_was_not_asked_for(tmp_path):
    mixed = [*town("overture", "AU", 3), *town("overture", "NZ", 2)]
    staged = writer.stage(mixed, tmp_path, only="AU")
    assert list(staged) == ["AU"] and staged["AU"].stats.rows == 3 and staged["AU"].stats.dropped_other_country == 2
    assert sorted(writer.stage(mixed, tmp_path / "all")) == ["AU", "NZ"]
