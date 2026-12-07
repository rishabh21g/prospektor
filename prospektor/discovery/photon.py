"""Photon: places for a name that is still being typed. OpenStreetMap data, no key.

Nominatim answers a finished name with one place and forbids search-as-you-type; Photon is built
for it. A chosen suggestion is stored under its label, so the search resolves it without asking again.
"""

import os
from typing import Any

import httpx
from pydantic import BaseModel

from prospektor.core.models import BBox
from prospektor.discovery.geocode import USER_AGENT, bbox_around

URL_ENV = "PROSPEKTOR_PHOTON_URL"
DEFAULT_URL = "https://photon.komoot.io/api/"
# The areas a search can be run over. Streets and houses are left out.
LAYERS = ("city", "district", "locality", "county", "state", "country")
TIMEOUT_S = 4.0
# A place Photon gives no extent for is a point: this much around it.
_POINT_KM = 2.0
# Smaller than a county, so the county tells two places of one name apart.
_WITHIN_A_COUNTY = frozenset({"city", "district", "locality"})


class Suggestion(BaseModel, frozen=True):
    name: str  # the label a person chooses, and the key the place is cached under
    lat: float
    lng: float
    bbox: BBox
    country: str | None = None  # ISO 3166-1 alpha-2
    kind: str | None = None  # one of LAYERS


def _label(properties: dict[str, Any]) -> str:
    kind = properties.get("type")
    parts = [
        properties.get("name"),
        properties.get("city") if kind in ("district", "locality") else None,
        properties.get("county") if kind in _WITHIN_A_COUNTY else None,
        properties.get("state"),
        properties.get("country"),
    ]
    return ", ".join(dict.fromkeys(part.strip() for part in parts if part and part.strip()))


def _suggestion(feature: dict[str, Any]) -> Suggestion | None:
    properties = feature.get("properties") or {}
    point = (feature.get("geometry") or {}).get("coordinates") or []
    if not properties.get("name") or len(point) < 2:
        return None
    lng, lat = float(point[0]), float(point[1])
    extent = properties.get("extent")
    if extent and len(extent) == 4:
        # Photon's order: west, north, east, south.
        west, north, east, south = (float(value) for value in extent)
        bbox = BBox(west=west, south=south, east=east, north=north)
    else:
        bbox = bbox_around(lat, lng, _POINT_KM)
    code = properties.get("countrycode")
    return Suggestion(
        name=_label(properties), lat=lat, lng=lng, bbox=bbox, country=code.upper() if code else None, kind=properties.get("type")
    )


def suggestions(payload: dict[str, Any], limit: int) -> list[Suggestion]:
    """Photon's answer as places, best match first, one per label."""
    found: dict[str, Suggestion] = {}
    for feature in payload.get("features") or []:
        place = _suggestion(feature)
        if place is not None:
            found.setdefault(place.name.lower(), place)
    return list(found.values())[:limit]


def search(query: str, limit: int, client: httpx.Client | None = None) -> list[Suggestion]:
    """Ask Photon. Blocking. Raises httpx.HTTPError when it cannot be reached or refuses."""
    params = [("q", query), ("limit", str(limit * 2)), ("lang", "en"), *(("layer", layer) for layer in LAYERS)]
    get = client.get if client is not None else httpx.get
    response = get(
        os.environ.get(URL_ENV) or DEFAULT_URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_S
    )
    response.raise_for_status()
    return suggestions(response.json(), limit)
