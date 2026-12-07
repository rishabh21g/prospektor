import pytest

from prospektor.discovery.geocode import bbox_around, haversine_km, parse_radius, resolve_region


def test_parse_radius():
    assert parse_radius("25km") == 25
    assert parse_radius(" 2.5 KM ") == 2.5
    assert parse_radius("10") == 10
    with pytest.raises(ValueError):
        parse_radius("far")
    with pytest.raises(ValueError):
        parse_radius("0km")


def test_bbox_around_spans_the_radius():
    bbox = bbox_around(-33.8688, 151.2093, 25)
    assert haversine_km(-33.8688, 151.2093, bbox.north, 151.2093) == pytest.approx(25, rel=0.02)
    assert haversine_km(-33.8688, 151.2093, -33.8688, bbox.east) == pytest.approx(25, rel=0.02)


def test_latlng_region_needs_no_geocoder(tmp_path):
    region = resolve_region("-33.8688, 151.2093", 5, tmp_path)
    assert (region.lat, region.lng, region.radius_km) == (-33.8688, 151.2093, 5)
    assert region.bbox.south < -33.8688 < region.bbox.north


def test_latlng_region_requires_radius(tmp_path):
    with pytest.raises(ValueError):
        resolve_region("-33.8688,151.2093", None, tmp_path)
