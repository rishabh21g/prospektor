"""Shapes of the category and region endpoints."""

from typing import Literal

from pydantic import BaseModel


class Category(BaseModel):
    id: str
    label: str
    parent_id: str | None = None
    path: list[str]
    aliases: list[str]
    sources: list[str]


class CategoryMatch(Category):
    match: Literal["exact", "alias", "prefix", "fuzzy"]
    # None when no area was sent, or the count could not be made in time.
    approx_count: int | None = None


class CategoryNode(Category):
    child_count: int


class CategoryMatches(BaseModel):
    data: list[CategoryMatch]


class CategoryNodes(BaseModel):
    data: list[CategoryNode]


class Place(BaseModel):
    name: str
    lat: float
    lng: float
    bbox: list[float]
    country: str | None = None
    kind: str | None = None


class Places(BaseModel):
    data: list[Place]
