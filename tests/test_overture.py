import json
import time

import httpx
import pytest

from prospektor.discovery import overture
from prospektor.discovery.overture import FALLBACK_RELEASE, current_release


@pytest.fixture(autouse=True)
def no_pin(monkeypatch):
    monkeypatch.delenv("PROSPEKTOR_OVERTURE_RELEASE", raising=False)


def unreachable() -> str:
    raise httpx.ConnectError("catalog down")


def remember(tmp_path, release: str, age_seconds: float) -> None:
    record = tmp_path / "overture" / "release.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"release": release, "checked_at": time.time() - age_seconds}))


def test_environment_pin_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", "2026-01-01.0")
    assert current_release(tmp_path, fetch=lambda: pytest.fail("asked the catalog")) == "2026-01-01.0"


def test_latest_release_is_looked_up_and_remembered(tmp_path):
    assert current_release(tmp_path, fetch=lambda: "2026-10-22.0") == "2026-10-22.0"
    assert current_release(tmp_path, fetch=lambda: pytest.fail("asked the catalog twice in a day")) == "2026-10-22.0"


def test_a_day_old_answer_is_checked_again(tmp_path):
    remember(tmp_path, "2026-09-23.1", age_seconds=25 * 3600)
    assert current_release(tmp_path, fetch=lambda: "2026-10-22.0") == "2026-10-22.0"


def test_catalog_failure_keeps_the_last_known_release(tmp_path):
    remember(tmp_path, "2026-10-22.0", age_seconds=25 * 3600)
    assert current_release(tmp_path, fetch=unreachable) == "2026-10-22.0"


def test_catalog_failure_with_nothing_known_uses_the_fallback(tmp_path):
    assert current_release(tmp_path, fetch=unreachable) == FALLBACK_RELEASE


def test_an_unexpected_release_name_is_rejected(tmp_path):
    assert current_release(tmp_path, fetch=lambda: "x'; DROP TABLE places; --") == FALLBACK_RELEASE
    assert not (tmp_path / "overture" / "release.json").exists()


def test_cache_path_changes_with_the_release(tmp_path):
    bbox = overture.BBox(west=151.0, south=-34.0, east=151.4, north=-33.7)
    assert overture.region_cache_path(bbox, tmp_path, "2026-09-23.1") != overture.region_cache_path(
        bbox, tmp_path, "2026-10-22.0"
    )
