"""Account rows, as the platform admin's `AdminUser` and `AdminOrg`."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row

from prospektor.interfaces.api_v2.schemas.admin import AdminOrg, AdminUser
from prospektor.interfaces.api_v2.schemas.auth import MembershipOf


def admin_user(row: Row[Any], memberships: Sequence[Row[Any]]) -> AdminUser:
    return AdminUser(
        id=row.id,
        email=row.email,
        name=row.name,
        email_verified=row.email_verified,
        disabled=row.disabled,
        created_at=row.created_at,
        last_login_at=row.last_login_at,
        memberships=[MembershipOf(org_id=held.org_id, org_name=held.org_name, role=held.role) for held in memberships],
    )


def admin_org(row: Row[Any], searches: int) -> AdminOrg:
    return AdminOrg(
        id=row.id,
        name=row.name,
        country=row.country,
        created_at=row.created_at,
        balance=row.credit_balance,
        reserved=row.credit_reserved,
        members=row.members,
        searches=searches,
    )
