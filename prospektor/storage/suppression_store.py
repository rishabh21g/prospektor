"""`suppression_entries` for the API: an org's own entries, look-ups, and suppression applied to stored leads.

`storage/suppression.py` loads a whole snapshot for a search's stages. Here every read asks only for
the entries that could match the values in hand, so a page of leads costs one
indexed query however long the lists are. Matching is the local pipeline's (`core/suppression.py`): an email entry
blocks that address, a domain entry blocks the domain, its subdomains and every address at them.
"""

import base64
import hashlib
import secrets
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol, TypeVar
from urllib.parse import urlsplit

from sqlalchemy import Row, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.emails import email_domain
from prospektor.core.normalize import clean_url

# The local pipeline's own hashing and parent-domain walk, so the CLI and the API agree on what an entry covers.
from prospektor.core.suppression import _hash, _parents, normalise
from prospektor.db import models
from prospektor.storage.suppression import LoadedSuppression

ENTRIES = models.SuppressionEntry.__table__
TOKENS = models.AuthToken.__table__

ORIGINS = ("manual", "import", "lead_action", "integration", "operator")
REMOVAL_PURPOSE = "removal"
REMOVAL_TOKEN_TTL = timedelta(days=7)
_ROWS_PER_STATEMENT = 1000
_HASHES_PER_QUERY = 10_000
_KIND_CODES = {"email": b"e", "domain": b"d"}
_CODE_KINDS = {code: kind for kind, code in _KIND_CODES.items()}
_DIGEST_BYTES = 32

_ADD_GLOBAL = text("SELECT add_global_suppression(:kind, :value_hash, :token_id)")


def value_hash(normalised: str) -> bytes:
    """What `suppression_entries.value_hash` holds: the bytes of `core.suppression`'s hex digest."""
    return bytes.fromhex(_hash(normalised))


def parse(value: str) -> tuple[str, bytes]:
    """`(kind, value_hash)` of an email or a registrable domain. Raises ValueError as `normalise` does."""
    kind, normalised = normalise(value)
    return kind, value_hash(normalised)


@dataclass(frozen=True)
class NewEntry:
    kind: str
    value_hash: bytes
    reason: str | None = None
    source_ref: str | None = None


def _chunks[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


async def add_entries(
    session: AsyncSession, org_id: str, entries: Iterable[NewEntry], *, source: str, user_id: str | None = None
) -> int:
    """Add the org's entries that are not there yet; how many were new.

    Two requests adding one value at once: the unique index makes the second wait for the first and
    then insert nothing. Rows go in one order in every transaction, so two bulk adds cannot deadlock.
    """
    unique = {(entry.kind, entry.value_hash): entry for entry in entries}
    rows = [
        {
            "org_id": org_id,
            "kind": entry.kind,
            "value_hash": entry.value_hash,
            "source": source,
            "source_ref": entry.source_ref,
            "reason": entry.reason,
            "created_by_user_id": user_id,
        }
        for _, entry in sorted(unique.items())
    ]
    added = 0
    statement = insert(ENTRIES).on_conflict_do_nothing().returning(ENTRIES.c.id)
    for chunk in _chunks(rows, _ROWS_PER_STATEMENT):
        added += len((await session.execute(statement.values(chunk))).all())
    return added


def _filters(org_id: str, kind: str | None, origin: str | None, hashed: bytes | None) -> list[Any]:
    conditions = [ENTRIES.c.org_id == org_id]
    if kind is not None:
        conditions.append(ENTRIES.c.kind == kind)
    if origin == "integration":
        conditions.append(ENTRIES.c.source.like("integration:%"))
    elif origin is not None:
        conditions.append(ENTRIES.c.source == origin)
    if hashed is not None:
        conditions.append(ENTRIES.c.value_hash == hashed)
    return conditions


async def list_entries(
    session: AsyncSession,
    org_id: str,
    *,
    kind: str | None = None,
    origin: str | None = None,
    hashed: bytes | None = None,
    before_id: int | None = None,
    limit: int,
) -> list[Row]:
    """The org's own entries, newest first. The global list is never listed."""
    conditions = _filters(org_id, kind, origin, hashed)
    if before_id is not None:
        conditions.append(ENTRIES.c.id < before_id)
    found = await session.execute(select(ENTRIES).where(*conditions).order_by(ENTRIES.c.id.desc()).limit(limit))
    return list(found.all())


async def count_entries(
    session: AsyncSession, org_id: str, *, kind: str | None = None, origin: str | None = None, hashed: bytes | None = None
) -> int:
    counted = await session.execute(select(func.count()).select_from(ENTRIES).where(*_filters(org_id, kind, origin, hashed)))
    return counted.scalar_one()


async def delete_entry(session: AsyncSession, org_id: str, entry_id: int) -> bool:
    deleted = await session.execute(
        ENTRIES.delete().where(ENTRIES.c.id == entry_id, ENTRIES.c.org_id == org_id).returning(ENTRIES.c.id)
    )
    return deleted.first() is not None


def _host_of(url: str | None) -> str | None:
    cleaned = clean_url(url)
    if not cleaned:
        return None
    try:
        return urlsplit(cleaned).hostname
    except ValueError:
        return None


def _domain_candidates(host: str | None) -> set[tuple[str, str]]:
    return {("domain", _hash(parent)) for parent in _parents(host)} if host else set()


def _email_candidates(email: str) -> set[tuple[str, str]]:
    email = email.strip().lower()
    return {("email", _hash(email))} | _domain_candidates(email_domain(email))


async def _stored(session: AsyncSession, org_id: str, candidates: set[tuple[str, str]]) -> list[Row]:
    """The org's and the global entries among `candidates`, through `suppression_lookup`."""
    digests = sorted({bytes.fromhex(digest) for _, digest in candidates})
    rows: list[Row] = []
    for chunk in _chunks(digests, _HASHES_PER_QUERY):
        found = await session.execute(
            select(ENTRIES.c.org_id, ENTRIES.c.kind, ENTRIES.c.value_hash).where(
                or_(ENTRIES.c.org_id == org_id, ENTRIES.c.org_id.is_(None)), ENTRIES.c.value_hash.in_(chunk)
            )
        )
        rows += [row for row in found if (row.kind, row.value_hash.hex()) in candidates]
    return rows


async def matching(
    session: AsyncSession, org_id: str, *, emails: Iterable[str] = (), sites: Iterable[str | None] = ()
) -> LoadedSuppression:
    """A suppression list holding just the entries that can block one of these values.

    `blocks_email` and `blocks_site` on it answer exactly as the full list would for those values.
    """
    candidates: set[tuple[str, str]] = set()
    for email in emails:
        candidates |= _email_candidates(email)
    for site in sites:
        candidates |= _domain_candidates(_host_of(site))
    if not candidates:
        return LoadedSuppression(set())
    return LoadedSuppression({(row.kind, row.value_hash.hex()) for row in await _stored(session, org_id, candidates)})


class _HasValue(Protocol):
    value: str


class SuppressibleLead(Protocol):
    """Any lead model: the local pipeline's `core.models.Lead`, the API's `Lead`, an export row."""

    website: str | None
    emails: Sequence[_HasValue]

    def model_copy(self, *, update: dict[str, Any]) -> Any: ...


L = TypeVar("L", bound=SuppressibleLead)


def apply_suppression(leads: Iterable[L], suppression: LoadedSuppression) -> list[L]:
    """Pure: drop leads whose website is suppressed and remove suppressed emails from the rest."""
    kept: list[L] = []
    for lead in leads:
        if suppression.blocks_site(lead.website):
            continue
        emails = [email for email in lead.emails if not suppression.blocks_email(email.value)]
        kept.append(lead if len(emails) == len(lead.emails) else lead.model_copy(update={"emails": emails}))
    return kept


async def visible_leads(session: AsyncSession, org_id: str, leads: Sequence[L]) -> list[L]:
    """What may leave the system of these stored leads, as the lists stand now.

    Call it on every page of leads before it is returned, exported or pushed: it also hides values
    stored before the opt-out, including those of searches imported from v1. One query per call.
    """
    if not leads:
        return []
    suppression = await matching(
        session,
        org_id,
        emails=(email.value for lead in leads for email in lead.emails),
        sites=(lead.website for lead in leads),
    )
    return apply_suppression(leads, suppression) if len(suppression) else list(leads)


@dataclass(frozen=True)
class Checked:
    value: str
    kind: str | None
    blocked: bool
    by: str | None  # "org", "global" or None


async def check_values(session: AsyncSession, org_id: str, values: Sequence[str]) -> list[Checked]:
    """Whether each value is on the org's list or the global one. A value that is neither kind is not blocked."""
    asked: list[tuple[str, str | None, set[tuple[str, str]]]] = []
    for value in values:
        try:
            kind, normalised = normalise(value)
        except ValueError:
            asked.append((value, None, set()))
            continue
        candidates = _email_candidates(normalised) if kind == "email" else _domain_candidates(normalised)
        asked.append((value, kind, candidates))
    wanted = set().union(*(candidates for _, _, candidates in asked))
    owners: dict[tuple[str, str], set[str]] = {}
    for row in await _stored(session, org_id, wanted) if wanted else []:
        owners.setdefault((row.kind, row.value_hash.hex()), set()).add("global" if row.org_id is None else "org")
    results = []
    for value, kind, candidates in asked:
        by = set().union(*(owners.get(candidate, set()) for candidate in candidates))
        results.append(Checked(value, kind, bool(by), "org" if "org" in by else "global" if by else None))
    return results


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _encode_token(kind: str, hashed: bytes) -> str:
    """The link's secret carries what to suppress, so nothing but its hash is stored with the request."""
    raw = _KIND_CODES[kind] + hashed + secrets.token_bytes(32)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _decode_token(token: str) -> tuple[str, bytes] | None:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except ValueError:
        return None
    if len(raw) != 1 + _DIGEST_BYTES + 32 or raw[:1] not in _CODE_KINDS:
        return None
    return _CODE_KINDS[raw[:1]], raw[1 : 1 + _DIGEST_BYTES]


async def open_removal_request(
    session: AsyncSession, kind: str, hashed: bytes, contact_email: str, now: datetime
) -> tuple[str, str]:
    """Record a public removal request as a single-use token. Returns the `tok_` id and the secret."""
    token_id, token = ids.new_id("tok"), _encode_token(kind, hashed)
    await session.execute(
        insert(TOKENS).values(
            id=token_id,
            purpose=REMOVAL_PURPOSE,
            token_hash=_token_hash(token),
            email=contact_email,
            created_at=now,
            expires_at=now + REMOVAL_TOKEN_TTL,
        )
    )
    return token_id, token


async def confirm_removal(session: AsyncSession, token: str, now: datetime) -> tuple[str, int] | None:
    """Use the token once and add its value to the global list. `(tok_ id, entry id)`, or None when refused.

    Two confirmations at once: the `UPDATE` lets one through. The entry is written by
    `add_global_suppression` only; a repeat for a listed value returns that entry.
    """
    decoded = _decode_token(token)
    if decoded is None:
        return None
    used = await session.execute(
        update(TOKENS)
        .where(
            TOKENS.c.token_hash == _token_hash(token),
            TOKENS.c.purpose == REMOVAL_PURPOSE,
            TOKENS.c.used_at.is_(None),
            TOKENS.c.expires_at > now,
        )
        .values(used_at=now)
        .returning(TOKENS.c.id)
    )
    token_id = used.scalar_one_or_none()
    if token_id is None:
        return None
    kind, hashed = decoded
    entry_id = (await session.execute(_ADD_GLOBAL, {"kind": kind, "value_hash": hashed, "token_id": token_id})).scalar_one()
    return token_id, entry_id
