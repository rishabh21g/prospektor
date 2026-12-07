"""Who is a platform admin: a session whose user's verified email is in the deployment's list.

Everyone else is answered `404 not_found`, exactly as an unmounted path would be: no credential, an
API key, an unverified address and an address that is not listed cannot be told apart.
"""

from dataclasses import replace
from typing import Annotated

from fastapi import Depends, Request

from prospektor.core.audit import Actor
from prospektor.core.identity import users
from prospektor.core.identity.errors import NotFound
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import Access, audit_actor, get_resources, optional_principal
from prospektor.interfaces.api_v2.errors import not_found


async def platform_admin(request: Request) -> Principal:
    """Read on every request, so a disabled or deleted admin is one no longer at once."""
    principal = optional_principal(request)
    resources = get_resources(request)
    if principal is None or principal.kind != "user" or not resources.settings.platform_admins:
        raise not_found()
    async with resources.sessions() as db, db.begin():
        try:
            user = await users.get(db, principal.user_id or "")
        except NotFound:
            raise not_found() from None
    if not resources.settings.is_platform_admin(user.email, user.email_verified):
        raise not_found()
    return principal


# Session only, any role. The list of emails is the real rule.
platform_admin.access = Access()  # type: ignore[attr-defined]

PlatformAdmin = Annotated[Principal, Depends(platform_admin)]


def operator_actor(request: Request, admin: PlatformAdmin) -> Actor:
    """The audit actor of an admin action: `operator`, the admin's user id, and no organisation yet."""
    return replace(audit_actor(request), actor_type="operator", actor_id=admin.user_id, org_id=None)


Operator = Annotated[Actor, Depends(operator_actor)]
