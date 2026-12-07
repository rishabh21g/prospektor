"""Rectangles for a source that caps what one query returns. Pure."""

import math

# west, south, east, north, depth: how a rectangle travels in a resume token.
Tile = tuple[float, float, float, float, int]

_KM_PER_DEGREE = 111.32


def side_m(tile: Tile) -> float:
    """The shorter side of the rectangle, in metres."""
    west, south, east, north, _ = tile
    height = (north - south) * _KM_PER_DEGREE
    width = (east - west) * _KM_PER_DEGREE * math.cos(math.radians((south + north) / 2))
    return min(height, width) * 1000


def splittable(tile: Tile, *, min_side_m: float, max_depth: int) -> bool:
    """False once a quarter of the tile would be narrower than the minimum, or the depth is used up."""
    return tile[4] < max_depth and side_m(tile) / 2 >= min_side_m


def quadrants(tile: Tile) -> list[Tile]:
    west, south, east, north, depth = tile
    mid_lng, mid_lat = (west + east) / 2, (south + north) / 2
    return [
        (west, south, mid_lng, mid_lat, depth + 1),
        (mid_lng, south, east, mid_lat, depth + 1),
        (west, mid_lat, mid_lng, north, depth + 1),
        (mid_lng, mid_lat, east, north, depth + 1),
    ]
