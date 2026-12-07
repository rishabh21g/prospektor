"""v2 identifiers: a short prefix plus a ULID. Pure functions only.

Imported v1 rows keep their own ids (`org_` + 10 hex), so an id is an opaque string everywhere
except here and in the partition bounds, which rely on a ULID's first 10 characters being its time.
"""

import hashlib
from datetime import UTC, datetime
from typing import Literal

from ulid import ULID

Prefix = Literal["org", "usr", "srch", "lead", "list", "conn", "sync", "key", "sess", "tok", "exp", "purge", "shr", "icp"]

_TIME_CHARS = 10
_SEED_BYTES = 10
_PLACE_KEY_SEPARATOR = b"\x1f"


def new_id(prefix: Prefix) -> str:
    """A fresh id for now, e.g. `srch_01M6A6FT00…`."""
    return f"{prefix}_{ULID()}"


def id_at(prefix: Prefix, when: datetime, seed: bytes) -> str:
    """The id for `when` whose random part is the first 80 bits of `seed`: same inputs, same id."""
    if len(seed) < _SEED_BYTES:
        raise ValueError(f"seed must be at least {_SEED_BYTES} bytes")
    timestamp = _milliseconds(when).to_bytes(6, "big")
    return f"{prefix}_{ULID.from_bytes(timestamp + seed[:_SEED_BYTES])}"


def lead_id(search_id: str, place_key: str, search_created_at: datetime) -> str:
    """Deterministic lead id, so re-running `resolve` inserts nothing twice."""
    digest = hashlib.sha256(search_id.encode() + _PLACE_KEY_SEPARATOR + place_key.encode()).digest()
    return id_at("lead", search_created_at, digest)


def legacy_search_id(job_id: str, job_created_at: datetime) -> str:
    """The `srch_` id of an imported v1 job."""
    return id_at("srch", job_created_at, hashlib.sha256(f"v1:{job_id}".encode()).digest())


def time_prefix(prefix: Prefix, when: datetime) -> str:
    """Lower bound of every id of this prefix made at or after `when`: a partition or range bound."""
    first = ULID.from_bytes(_milliseconds(when).to_bytes(6, "big") + bytes(_SEED_BYTES))
    return f"{prefix}_{str(first)[:_TIME_CHARS]}"


def id_time(value: str) -> datetime:
    """The time encoded in a prefixed ULID. Raises ValueError for a v1 id, which has none."""
    _, _, ulid = value.rpartition("_")
    return ULID.from_str(ulid).datetime


def _milliseconds(when: datetime) -> int:
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return int(when.timestamp() * 1000)


def place_key(source: str, source_record_id: str) -> str:
    """The stable identity of a place across searches: its source record, hashed."""
    return hashlib.sha256(source.encode() + _PLACE_KEY_SEPARATOR + source_record_id.encode()).hexdigest()[:32]
