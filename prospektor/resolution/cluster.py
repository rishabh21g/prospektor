"""Blocking and clustering: which pairs are compared, and which records end up as one business."""

import math
from collections import defaultdict
from collections.abc import Iterator
from itertools import combinations

from prospektor.resolution.config import Thresholds
from prospektor.resolution.keys import Entry
from prospektor.resolution.rules import STRONG, Match, distance_km, match

# (i, j, match) with i < j: indexes into the sorted entries.
Edge = tuple[int, int, Match]


class _Sets:
    def __init__(self, size: int):
        self._parent = list(range(size))

    def find(self, i: int) -> int:
        while self._parent[i] != i:
            self._parent[i] = self._parent[self._parent[i]]
            i = self._parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        # The smaller index stays the root, so the result does not depend on the order of the unions.
        low, high = sorted((self.find(i), self.find(j)))
        self._parent[high] = low

    def groups(self, members: list[int]) -> list[list[int]]:
        found: defaultdict[int, list[int]] = defaultdict(list)
        for i in members:
            found[self.find(i)].append(i)
        return list(found.values())


def _key_blocks(entries: list[Entry], max_block: int) -> Iterator[list[int]]:
    """Records sharing a phone, a domain, an address key or a registry id."""
    blocks: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
    for i, item in enumerate(entries):
        for phone in item.phones:
            blocks[("phone", phone)].append(i)
        if item.domain:
            blocks[("domain", item.domain)].append(i)
        if item.addr_key:
            blocks[("addr", item.addr_key)].append(i)
        if item.record.legal:
            blocks[("legal", f"{item.record.legal.scheme}:{item.record.legal.id}")].append(i)
    for members in blocks.values():
        # A switchboard number shared by a whole shopping centre links nothing.
        if 1 < len(members) <= max_block:
            yield members


def _grid_pairs(entries: list[Entry], near_km: float) -> Iterator[tuple[int, int]]:
    """A grid: cells at least near_km wide, each compared with itself and its neighbours."""
    located = [i for i, item in enumerate(entries) if item.pinned]
    if not located:
        return
    cell = near_km / 111.0
    mean_lat = sum(entries[i].record.lat for i in located) / len(located)
    lng_cell = cell / max(math.cos(math.radians(mean_lat)), 0.1)
    grid: defaultdict[tuple[int, int], list[int]] = defaultdict(list)
    for i in located:
        record = entries[i].record
        grid[(math.floor(record.lat / cell), math.floor(record.lng / lng_cell))].append(i)
    for (row, col), members in grid.items():
        yield from combinations(members, 2)
        # Half of the 8 neighbours; the other half is covered from the other side.
        for d_row, d_col in ((0, 1), (1, -1), (1, 0), (1, 1)):
            for j in grid.get((row + d_row, col + d_col), ()):
                for i in members:
                    yield i, j


def edges(entries: list[Entry], thresholds: Thresholds) -> list[Edge]:
    """Every matching pair that involves a candidate. Companions join a business; they never found one."""
    pairs: set[tuple[int, int]] = set()
    for members in _key_blocks(entries, thresholds.max_block):
        pairs.update(combinations(members, 2))
    pairs.update((min(i, j), max(i, j)) for i, j in _grid_pairs(entries, thresholds.near_km))
    found = []
    for i, j in sorted(pairs):
        if not (entries[i].is_candidate or entries[j].is_candidate):
            continue
        matched = match(entries[i], entries[j], thresholds)
        if matched:
            found.append((i, j, matched))
    return found


def _span_km(entries: list[Entry], members: list[int]) -> float:
    located = [entries[i] for i in members if entries[i].pinned]
    return max((distance_km(a, b) or 0.0 for a, b in combinations(located, 2)), default=0.0)


def clusters(entries: list[Entry], found: list[Edge], thresholds: Thresholds) -> list[list[int]]:
    """Groups of entry indexes. A cluster wider than the span limit is rebuilt from identifier matches only.

    Name matches chain along a high street (A near B, B near C); a shared phone or domain does not.
    """
    sets = _Sets(len(entries))
    for i, j, _ in found:
        sets.union(i, j)
    result = []
    for members in sets.groups(list(range(len(entries)))):
        if len(members) > 2 and _span_km(entries, members) > thresholds.max_cluster_span_km:
            strict = _Sets(len(entries))
            inside = set(members)
            for i, j, matched in found:
                if matched.rule in STRONG and i in inside and j in inside:
                    strict.union(i, j)
            result.extend(strict.groups(members))
        else:
            result.append(members)
    return result
