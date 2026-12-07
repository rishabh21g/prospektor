"""`prospektor-admin identity ...`: the v2 accounts in Postgres.

Needs PROSPEKTOR_DATABASE_URL, as `prospektor_admin`. Every change writes an `audit_log` row with
`actor_type = 'operator'`.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Any, TypeVar

import typer
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import Actor, audit
from prospektor.core.identity import api_keys, invitations, orgs, sessions, users
from prospektor.core.identity.errors import IdentityError
from prospektor.core.identity.links import link
from prospektor.core.identity.secrets_ import email_digest
from prospektor.core.identity.service import Identity
from prospektor.core.identity.settings import DEV_ORIGIN, Deployment, IdentitySettings
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import get_engine, get_session_factory

identity_app = typer.Typer(no_args_is_help=True, help="Accounts in Postgres (v2): organisations, users, API keys.")
org_app = typer.Typer(no_args_is_help=True, help="Organisations.")
user_app = typer.Typer(no_args_is_help=True, help="Users.")
key_app = typer.Typer(no_args_is_help=True, help="API keys.")
identity_app.add_typer(org_app, name="org")
identity_app.add_typer(user_app, name="user")
identity_app.add_typer(key_app, name="key")

OPERATOR = Actor(actor_type="operator")
OrgRef = Annotated[str, typer.Argument(help="Organisation id (org_...) or name.")]
Result = TypeVar("Result")


class _Origin(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", env_ignore_empty=True, extra="ignore")

    public_origin: str = DEV_ORIGIN


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(1)


def _run(work: Callable[[AsyncSession], Awaitable[Result]]) -> Result:
    """One transaction for one command, then close the pool this process opened."""

    async def run() -> Result:
        try:
            async with get_session_factory()() as db, db.begin():
                return await work(db)
        finally:
            await get_engine().dispose()

    try:
        return asyncio.run(run())
    except IdentityError as refused:
        raise _fail(refused.message) from None


async def _org_id(db: AsyncSession, ref: str) -> str:
    found = await orgs.find(db, ref)
    if not found:
        raise _fail(f"No organisation with id or name {ref!r}. See `prospektor-admin identity org list`.")
    if len(found) > 1:
        listed = ", ".join(row.id for row in found)
        raise _fail(f"{len(found)} organisations are named {ref!r}; use the id: {listed}")
    return found[0].id


@org_app.command("create")
def org_create(name: Annotated[str, typer.Argument(help="Display name; need not be unique.")]) -> None:
    """Create an organisation with no members, keys or credits. Invite its owner next."""

    async def work(db: AsyncSession) -> Any:
        org = await orgs.create_unowned(db, name)
        await audit(db, Actor(actor_type="operator", org_id=org.id), "org.create", target_type="org", target_id=org.id)
        return org

    org = _run(work)
    typer.echo(f"Created {org.id}  {org.name}")


@org_app.command("list")
def org_list() -> None:
    """List organisations with their credit balance and member count."""
    for row in _run(orgs.everything):
        typer.echo(f"{row.id}  {row.credit_balance:>8} credits  {row.members:>3} members  {row.name}")


@org_app.command("invite")
def org_invite(
    org: OrgRef,
    email: Annotated[str, typer.Argument(help="Who to invite.")],
    role: Annotated[str, typer.Option(help="owner, admin or member.")] = "owner",
) -> None:
    """Print a one-time invitation link: how an imported v1 organisation gets its first owner."""
    if role not in ("owner", "admin", "member"):
        raise _fail("--role is owner, admin or member.")
    days = IdentitySettings().invite_days

    async def work(db: AsyncSession) -> str:
        org_id = await _org_id(db, org)
        invitation, secret = await invitations.invite(
            db, org_id, users.clean_email(email), role, inviter_id=None, inviter_role="owner", days=days
        )
        meta = {"role": role, "email_sha256": email_digest(invitation.email)}
        actor = Actor(actor_type="operator", org_id=org_id)
        await audit(db, actor, "member.invited", target_type="invitation", target_id=invitation.id, meta=meta)
        return secret

    secret = _run(work)
    typer.echo(f"Valid for {timedelta(days=days).days} days, once. Pass it on over a trusted channel:", err=True)
    typer.echo(link(_Origin().public_origin, "invite", secret))


@user_app.command("list")
def user_list() -> None:
    """List users (never a password hash)."""
    for row in _run(users.everyone):
        state = "disabled" if row.disabled_at else ("verified" if row.email_verified else "unverified")
        typer.echo(f"{row.id}  {row.email}  {state}  {row.orgs} orgs  last sign-in {row.last_login_at or 'never'}")


@user_app.command("disable")
def user_disable(email: Annotated[str, typer.Argument(help="The user's email address.")]) -> None:
    """Block a user from signing in and end their sessions. Takes effect on the next request."""

    async def work(db: AsyncSession) -> int:
        found = await users.credentials(db, email.strip().lower())
        if found is None:
            raise _fail(f"No user with email {email!r}.")
        await users.disable(db, found.id)
        ended = await sessions.revoke_all(db, found.id, sessions.ADMIN)
        await audit(db, OPERATOR, "user.disabled", target_type="user", target_id=found.id, meta={"sessions_ended": ended})
        return ended

    typer.echo(f"Disabled {email}; {_run(work)} sessions ended.")


@user_app.command("reset-link")
def user_reset_link(email: Annotated[str, typer.Argument(help="The user's email address.")]) -> None:
    """Print a one-time password-reset link, valid one hour: the reset path while no email is sent."""

    async def work() -> str | None:
        try:
            identity = Identity(
                get_session_factory(), MemoryRateLimiter(), deployment=Deployment(origin=_Origin().public_origin)
            )
            return await identity.reset_link(email)
        finally:
            await get_engine().dispose()

    url = asyncio.run(work())
    if url is None:
        raise _fail(f"No active user with email {email!r}.")
    typer.echo("Valid for one hour, once. Pass it on over a trusted channel:", err=True)
    typer.echo(url)


@key_app.command("create")
def key_create(
    org: OrgRef,
    label: Annotated[str, typer.Option(help="What the key is for.")] = "",
    scopes: Annotated[str, typer.Option(help="Comma-separated: read, write, enrich.")] = "read,write",
) -> None:
    """Create an API key. The key is printed once and cannot be shown again."""
    wanted = [scope.strip() for scope in scopes.split(",") if scope.strip()]
    if not wanted or set(wanted) - set(api_keys.SCOPES):
        raise _fail("--scopes takes read, write and enrich.")

    async def work(db: AsyncSession) -> tuple[Any, str]:
        org_id = await _org_id(db, org)
        key, secret = await api_keys.create(db, org_id, label=label, scopes=wanted)
        actor = Actor(actor_type="operator", org_id=org_id)
        await audit(db, actor, "api_key.created", target_type="api_key", target_id=key.id, meta={"scopes": key.scopes})
        return key, secret

    key, secret = _run(work)
    typer.echo(f"Created {key.id}. Store the key now; only its hash is kept:", err=True)
    typer.echo(secret)


@key_app.command("list")
def key_list(org: OrgRef) -> None:
    """List an organisation's API keys (never the keys themselves)."""

    async def work(db: AsyncSession) -> list[Any]:
        return await api_keys.listing(db, await _org_id(db, org), include_revoked=True)

    for key in _run(work):
        state = f"revoked {key.revoked_at}" if key.revoked_at else f"last used {key.last_used_at or 'never'}"
        typer.echo(f"{key.id}  {key.hint}...  {','.join(key.scopes)}  {key.label or '-'}  {state}")


@key_app.command("revoke")
def key_revoke(key_id: Annotated[str, typer.Argument(help="Key id (key_...), from `key list`.")]) -> None:
    """Revoke an API key. Takes effect on the next request."""

    async def work(db: AsyncSession) -> None:
        org_id = await api_keys.revoke(db, None, key_id, None)
        actor = Actor(actor_type="operator", org_id=org_id)
        await audit(db, actor, "api_key.revoked", target_type="api_key", target_id=key_id)

    _run(work)
    typer.echo(f"Revoked {key_id}")
