"""`share_links`: made, listed and revoked by an org; found by a stranger's token.

Every statement an org's member causes names the org, beside row-level security. The token is
random, returned once by `create`, and kept only as its SHA-256.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from sqlalchemy import Row, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.db import models

LINKS = models.ShareLink.__table__

DEFAULT_DAYS = 7
MAX_DAYS = 30
MAX_LIVE = 50
_TOKEN_BYTES = 32

_LIVE = (LINKS.c.revoked_at.is_(None), LINKS.c.expires_at > func.now())
# One creation at a time per org, so the cap is exact when two members share at once.
_ONE_AT_A_TIME = text("SELECT pg_advisory_xact_lock(hashtext('share-link:' || :org_id))")
# The one way to a link without knowing its org (migration 0009): live links of live orgs only.
_BY_TOKEN = text("SELECT id, org_id, search_id, list_id, title, expires_at FROM share_link_by_token(:token_hash)")


class TooManyLinks(Exception):
    """The org already has `MAX_LIVE` links that are neither revoked nor expired."""


@dataclass(frozen=True)
class Target:
    kind: Literal["search", "list"]
    id: str


def new_token() -> str:
    """256 random bits, safe in a web address."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def target_of(row: Row) -> Target:
    return Target("search", row.search_id) if row.search_id else Target("list", row.list_id)


async def create(
    session: AsyncSession, org_id: str, *, target: Target, title: str, days: int, user_id: str | None
) -> tuple[Row, str]:
    """The new row and its token, which is not stored and cannot be asked for again."""
    await session.execute(_ONE_AT_A_TIME, {"org_id": org_id})
    live = select(func.count()).select_from(LINKS).where(LINKS.c.org_id == org_id, *_LIVE)
    if (await session.execute(live)).scalar_one() >= MAX_LIVE:
        raise TooManyLinks
    token = new_token()
    created = await session.execute(
        LINKS.insert()
        .values(
            id=ids.new_id("shr"),
            org_id=org_id,
            search_id=target.id if target.kind == "search" else None,
            list_id=target.id if target.kind == "list" else None,
            title=title,
            token_hash=token_hash(token),
            created_by_user_id=user_id,
            expires_at=func.now() + timedelta(days=days),
        )
        .returning(LINKS)
    )
    return created.one(), token


async def live(
    session: AsyncSession, org_id: str, *, search_id: str | None = None, list_id: str | None = None
) -> list[Row]:
    """The org's links that still open, newest first; narrowed to one search or list when named."""
    conditions = [LINKS.c.org_id == org_id, *_LIVE]
    if search_id is not None:
        conditions.append(LINKS.c.search_id == search_id)
    if list_id is not None:
        conditions.append(LINKS.c.list_id == list_id)
    found = await session.execute(select(LINKS).where(*conditions).order_by(LINKS.c.id.desc()).limit(MAX_LIVE))
    return list(found.all())


async def revoke(session: AsyncSession, org_id: str, link_id: str) -> Row | None:
    """Final. None for another org's link, an unknown one, or one already revoked."""
    revoked = await session.execute(
        LINKS.update()
        .where(LINKS.c.id == link_id, LINKS.c.org_id == org_id, LINKS.c.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(LINKS)
    )
    return revoked.one_or_none()


async def by_token(session: AsyncSession, token: str) -> Row | None:
    """The live link this token opens, with its org. None for every token that opens nothing."""
    found = await session.execute(_BY_TOKEN, {"token_hash": token_hash(token)})
    return found.one_or_none()
