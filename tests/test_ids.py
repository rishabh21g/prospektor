from datetime import UTC, datetime, timedelta

import pytest

from prospektor.core import ids

NOVEMBER = datetime(2026, 11, 1, tzinfo=UTC)


def test_new_id_is_prefix_and_ulid() -> None:
    value = ids.new_id("srch")
    prefix, _, ulid = value.partition("_")
    assert prefix == "srch"
    assert len(ulid) == 26
    assert abs(ids.id_time(value) - datetime.now(UTC)) < timedelta(minutes=1)


def test_new_ids_are_unique_and_sort_by_time() -> None:
    assert len({ids.new_id("org") for _ in range(1000)}) == 1000
    earlier = ids.id_at("lead", NOVEMBER, b"\xff" * 10)
    later = ids.id_at("lead", NOVEMBER + timedelta(milliseconds=1), bytes(10))
    assert earlier < later


def test_time_prefix_matches_the_schema_chapter_bounds() -> None:
    # The bounds of the 2026-11 partition.
    assert ids.time_prefix("lead", NOVEMBER) == "lead_01M6A6FT00"
    assert ids.time_prefix("lead", datetime(2026, 12, 1, tzinfo=UTC)) == "lead_01M8QEDC00"


def test_lead_id_is_deterministic_and_carries_the_search_time() -> None:
    created = datetime(2026, 11, 5, 9, 30, tzinfo=UTC)
    first = ids.lead_id("srch_a", "place-1", created)
    assert first == ids.lead_id("srch_a", "place-1", created)
    assert first != ids.lead_id("srch_a", "place-2", created)
    assert first != ids.lead_id("srch_b", "place-1", created)
    assert ids.id_time(first) == created
    assert first.startswith(ids.time_prefix("lead", created))


def test_lead_id_separator_keeps_search_and_place_apart() -> None:
    created = datetime(2026, 11, 5, tzinfo=UTC)
    assert ids.lead_id("srch_ab", "c", created) != ids.lead_id("srch_a", "bc", created)


def test_legacy_search_id_is_a_function_of_the_v1_job() -> None:
    created = datetime(2026, 9, 1, 12, tzinfo=UTC)
    value = ids.legacy_search_id("0123456789ab", created)
    assert value.startswith("srch_")
    assert value == ids.legacy_search_id("0123456789ab", created)
    assert value != ids.legacy_search_id("ba9876543210", created)
    assert ids.id_time(value) == created


def test_naive_datetime_is_read_as_utc() -> None:
    assert ids.time_prefix("lead", datetime(2026, 11, 1)) == "lead_01M6A6FT00"


def test_id_time_rejects_a_v1_id() -> None:
    with pytest.raises(ValueError):
        ids.id_time("org_0123456789")


def test_id_at_needs_eighty_bits_of_seed() -> None:
    with pytest.raises(ValueError):
        ids.id_at("lead", NOVEMBER, b"short")
