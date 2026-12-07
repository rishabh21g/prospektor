"""`lists` and `list_leads`: saved, named collections of an org's leads.

Membership changes are set-based: one `INSERT ... SELECT` or `DELETE` over the selection, never a
row per lead in Python. Every statement names the org as well as relying on row-level security.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Row, Text, cast, func, literal, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.db import models
from prospektor.storage.lead_selection import LEADS, Selection, matching_ids

LISTS = models.LeadList.__table__
LIST_LEADS = models.ListLead.__table__

_LIVE = LISTS.c.archived_at.is_(None)
_NAME_INDEX = "lists_org_name"


class NameTaken(Exception):
    """Another live list of the org has this name, whatever its letter case."""


class TooManySelected(Exception):
    def __init__(self, limit: int):
        super().__init__(f"more than {limit} leads selected")
        self.limit = limit


@dataclass(frozen=True)
class Changed:
    matched: int
    affected: int


def _mine(org_id: str, list_id: str) -> list[Any]:
    return [LISTS.c.id == list_id, LISTS.c.org_id == org_id, _LIVE]


async def create(session: AsyncSession, org_id: str, *, name: str, description: str, user_id: str | None) -> Row:
    """Two requests creating one name at once: the unique index lets one in and the other is `NameTaken`."""
    created = await session.execute(
        insert(LISTS)
        .values(id=ids.new_id("list"), org_id=org_id, name=name, description=description, created_by_user_id=user_id)
        .on_conflict_do_nothing(index_elements=[LISTS.c.org_id, func.lower(LISTS.c.name)], index_where=_LIVE)
        .returning(LISTS)
    )
    row = created.one_or_none()
    if row is None:
        raise NameTaken
    return row


async def get(session: AsyncSession, org_id: str, list_id: str) -> Row | None:
    return (await session.execute(select(LISTS).where(*_mine(org_id, list_id)))).one_or_none()


async def page(
    session: AsyncSession, org_id: str, *, q: str | None, after: tuple[datetime, str] | None, limit: int
) -> list[Row]:
    """Most recently changed first, the id as the tie-breaker."""
    conditions = [LISTS.c.org_id == org_id, _LIVE]
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
        conditions.append(LISTS.c.name.ilike(f"%{escaped}%", escape="\\"))
    if after is not None:
        conditions.append(tuple_(LISTS.c.updated_at, LISTS.c.id) < tuple_(*after))
    found = await session.execute(
        select(LISTS).where(*conditions).order_by(LISTS.c.updated_at.desc(), LISTS.c.id.desc()).limit(limit)
    )
    return list(found.all())


async def rename(
    session: AsyncSession, org_id: str, list_id: str, *, name: str | None, description: str | None
) -> Row | None:
    values: dict[str, Any] = {"updated_at": func.now()}
    if name is not None:
        values["name"] = name
    if description is not None:
        values["description"] = description
    try:
        # A savepoint, so a refused name leaves the request's transaction usable.
        async with session.begin_nested():
            changed = await session.execute(LISTS.update().where(*_mine(org_id, list_id)).values(**values).returning(LISTS))
    except IntegrityError as error:
        if _NAME_INDEX in str(error.orig):
            raise NameTaken from None
        raise
    return changed.one_or_none()


async def delete(session: AsyncSession, org_id: str, list_id: str) -> bool:
    """The memberships go with the list; the leads stay."""
    deleted = await session.execute(LISTS.delete().where(*_mine(org_id, list_id)).returning(LISTS.c.id))
    return deleted.first() is not None


async def _lock(session: AsyncSession, org_id: str, list_id: str) -> bool:
    """The list's row lock: membership changes of one list run one after another, and not beside its deletion."""
    found = await session.execute(select(LISTS.c.id).where(*_mine(org_id, list_id)).with_for_update())
    return found.first() is not None


async def _matched(session: AsyncSession, org_id: str, selection: Selection, limit: int) -> int:
    """How many leads the selection names, counting no further than one past the limit."""
    capped = matching_ids(org_id, selection).limit(limit + 1).subquery()
    matched = (await session.execute(select(func.count()).select_from(capped))).scalar_one()
    if matched > limit:
        raise TooManySelected(limit)
    return matched


_RECOUNT = text("""
UPDATE lists SET updated_at = now(),
       lead_count = (SELECT count(*) FROM list_leads WHERE list_id = :list_id AND org_id = :org_id)
 WHERE id = :list_id AND org_id = :org_id
""")


async def add_leads(
    session: AsyncSession, org_id: str, list_id: str, selection: Selection, *, user_id: str | None, limit: int
) -> Changed | None:
    """Add the selected leads; None when the org has no such list. Adding a member again changes nothing.

    Concurrent adds of the same leads: the row lock orders them, and `ON CONFLICT DO NOTHING` on the
    primary key would keep the second from inserting a duplicate even without it.
    """
    if not await _lock(session, org_id, list_id):
        return None
    matched = await _matched(session, org_id, selection, limit)
    wanted = matching_ids(org_id, selection).subquery()
    # Rows go in id order in every transaction, so two adds to different lists cannot deadlock.
    rows = select(
        cast(literal(list_id), Text), wanted.c.id, cast(literal(org_id), Text), cast(literal(user_id), Text)
    ).order_by(wanted.c.id)
    added = await session.execute(
        insert(LIST_LEADS)
        .from_select(["list_id", "lead_id", "org_id", "added_by_user_id"], rows)
        .on_conflict_do_nothing()
        .returning(LIST_LEADS.c.lead_id)
    )
    affected = len(added.all())
    await session.execute(_RECOUNT, {"list_id": list_id, "org_id": org_id})
    return Changed(matched, affected)


async def remove_leads(
    session: AsyncSession, org_id: str, list_id: str, selection: Selection, *, limit: int
) -> Changed | None:
    if not await _lock(session, org_id, list_id):
        return None
    matched = await _matched(session, org_id, selection, limit)
    removed = await session.execute(
        LIST_LEADS.delete()
        .where(
            LIST_LEADS.c.list_id == list_id,
            LIST_LEADS.c.org_id == org_id,
            LIST_LEADS.c.lead_id.in_(matching_ids(org_id, selection)),
        )
        .returning(LIST_LEADS.c.lead_id)
    )
    affected = len(removed.all())
    await session.execute(_RECOUNT, {"list_id": list_id, "org_id": org_id})
    return Changed(matched, affected)


__all__ = [
    "LEADS",
    "Changed",
    "NameTaken",
    "TooManySelected",
    "add_leads",
    "create",
    "delete",
    "get",
    "page",
    "remove_leads",
    "rename",
]
