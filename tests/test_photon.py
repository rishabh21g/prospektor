"""Photon's answers as place suggestions. No network: the payload is a recorded shape."""

import httpx
import pytest

from prospektor.core.models import BBox
from prospektor.discovery import photon


def feature(name: str, kind: str, point: tuple[float, float], **properties) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(point)},
        "properties": {"name": name, "type": kind, **properties},
    }


DELHI = {
    "features": [
        feature("Delhi", "state", (77.22, 28.65), country="India", countrycode="IN", extent=[76.84, 28.88, 77.35, 28.4]),
        feature("Delhi", "city", (77.22, 28.65), state="Delhi", country="India", countrycode="IN", extent=[76.84, 28.88, 77.35, 28.4]),
        feature("Delhi", "city", (-91.33, 42.43), county="Delaware", state="Iowa", country="United States", countrycode="US", extent=[-91.34, 42.44, -91.32, 42.42]),
        feature("Delhi", "district", (-74.91, 42.27), city="Delhi", county="Delaware", state="New York", country="United States", countrycode="US"),
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": []}, "properties": {"name": "Nowhere"}},
        feature("", "city", (0, 0)),
    ]
}  # fmt: skip


def test_a_suggestion_carries_its_label_country_kind_and_box() -> None:
    found = photon.suggestions(DELHI, 5)

    # The state and the city of one name and one country share a label: the first, Photon's best, is kept.
    assert [place.name for place in found] == [
        "Delhi, India",
        "Delhi, Delaware, Iowa, United States",
        "Delhi, Delaware, New York, United States",
    ]
    assert (found[0].kind, found[0].country, (found[0].lat, found[0].lng)) == ("state", "IN", (28.65, 77.22))
    # Photon's extent is west, north, east, south.
    assert found[0].bbox == BBox(west=76.84, south=28.4, east=77.35, north=28.88)


def test_a_place_without_an_extent_gets_a_small_box_around_its_point() -> None:
    village = photon.suggestions(DELHI, 5)[2]

    assert village.bbox.west < -74.91 < village.bbox.east and village.bbox.south < 42.27 < village.bbox.north
    assert village.bbox.north - village.bbox.south < 0.1


def test_the_limit_is_kept() -> None:
    assert len(photon.suggestions(DELHI, 2)) == 2


def test_search_asks_for_areas_only_and_reads_the_answer(monkeypatch) -> None:
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=DELHI)

    monkeypatch.setenv(photon.URL_ENV, "https://photon.test/api/")
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        found = photon.search("delh", 2, client)

    assert [place.name for place in found] == ["Delhi, India", "Delhi, Delaware, Iowa, United States"]
    params = asked[0].url.params
    assert (asked[0].url.host, params["q"], params["lang"]) == ("photon.test", "delh", "en")
    assert params.get_list("layer") == list(photon.LAYERS) and "street" not in params.get_list("layer")


def test_search_raises_when_photon_refuses() -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        with pytest.raises(httpx.HTTPError):
            photon.search("delhi", 5, client)
