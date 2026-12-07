import json
import math
import re
from pathlib import Path

import httpx

from prospektor.core.files import write_atomic
from prospektor.core.models import BBox, Region

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "prospektor/0.1 (lead discovery CLI)"
_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


class RegionNotFound(Exception):
    pass


def parse_radius(text: str) -> float:
    """'25km', '25 km' or '25' -> 25.0"""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:km)?\s*", text.lower())
    if not match or float(match.group(1)) <= 0:
        raise ValueError(f"Invalid radius: {text!r} (expected e.g. '25km')")
    return float(match.group(1))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def bbox_around(lat: float, lng: float, radius_km: float) -> BBox:
    d_lat = radius_km / 111.0
    d_lng = radius_km / (111.0 * max(math.cos(math.radians(lat)), 0.01))
    return BBox(west=lng - d_lng, south=lat - d_lat, east=lng + d_lng, north=lat + d_lat)


def cache_key(query: str) -> str:
    return query.strip().lower()


def lookup(query: str) -> dict:
    """Ask Nominatim for a place name: {name, lat, lng, bbox}. Raises RegionNotFound."""
    response = httpx.get(
        NOMINATIM_URL,
        params={"q": query, "format": "jsonv2", "limit": 1},
        headers={"User-Agent": USER_AGENT},
        timeout=20,
    )
    response.raise_for_status()
    results = response.json()
    if not results:
        raise RegionNotFound(f"Could not find region: {query!r}")
    south, north, west, east = (float(v) for v in results[0]["boundingbox"])
    return {
        "name": results[0]["display_name"],
        "lat": float(results[0]["lat"]),
        "lng": float(results[0]["lon"]),
        "bbox": {"west": west, "south": south, "east": east, "north": north},
    }


def geocode(query: str, cache_dir: Path) -> dict:
    """Look up a place name with Nominatim, caching results on disk."""
    cache_file = cache_dir / "geocode.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    key = cache_key(query)
    if key not in cache:
        cache[key] = lookup(query)
        write_atomic(cache_file, json.dumps(cache, indent=2))
    return cache[key]


def is_coordinates(query: str) -> bool:
    return bool(_LATLNG.match(query))


def region_of(query: str, radius_km: float | None, place: dict | None) -> Region:
    """The Region for 'lat,lng' (place is None) or for a geocoded place, with an optional radius.

    With a radius, the region is a circle around the centre. Without one, it is
    the bounding box the geocoder returns for the place.
    """
    match = _LATLNG.match(query)
    if match:
        if radius_km is None:
            raise ValueError("A radius is required when the region is given as 'lat,lng'")
        lat, lng = float(match.group(1)), float(match.group(2))
        return Region(name=query.strip(), lat=lat, lng=lng, bbox=bbox_around(lat, lng, radius_km), radius_km=radius_km)

    if radius_km is None:
        bbox = BBox(**place["bbox"])
    else:
        bbox = bbox_around(place["lat"], place["lng"], radius_km)
    return Region(name=place["name"], lat=place["lat"], lng=place["lng"], bbox=bbox, radius_km=radius_km)


def resolve_region(query: str, radius_km: float | None, cache_dir: Path) -> Region:
    """Turn 'Sydney NSW' or '-33.87,151.21' plus an optional radius into a Region."""
    return region_of(query, radius_km, None if is_coordinates(query) else geocode(query, cache_dir))
