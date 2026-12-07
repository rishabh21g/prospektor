"""Who is calling, and for which organisation. Shared by the API and the identity services."""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

Role = Literal["member", "admin", "owner"]
Scope = Literal["read", "write", "enrich"]

ROLE_RANK: dict[str, int] = {"member": 1, "admin": 2, "owner": 3}


class Principal(BaseModel):
    """A signed-in user (through a session) or an API key. `org_id` is the active organisation."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["user", "api_key"]
    org_id: str | None = None
    user_id: str | None = None
    role: Role | None = None
    session_id: str | None = None
    key_id: str | None = None
    scopes: frozenset[str] = frozenset()

    @property
    def actor_id(self) -> str:
        """The id rate limits, audit rows and logs name: the key for a key, the user for a session."""
        actor = self.key_id if self.kind == "api_key" else self.user_id
        if actor is None:
            raise ValueError(f"A {self.kind} principal without its id.")
        return actor

    def has_role(self, minimum: str) -> bool:
        return self.role is not None and ROLE_RANK[self.role] >= ROLE_RANK[minimum]


class OrgContext(BaseModel):
    """The first argument of every repository method that touches a tenant table."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    actor_type: Literal["user", "api_key", "operator", "system"]
    actor_id: str | None = None


class Authenticator(Protocol):
    """Credential look-ups, implemented by `prospektor/core/identity/`. None means "not valid".

    Both read only account tables (no tenant policy), so they need no organisation to be set.
    """

    async def session(self, cookie_value: str) -> Principal | None:
        """The live session behind the cookie's token: not expired, not revoked."""
        ...

    async def api_key(self, token: str) -> Principal | None:
        """The key behind a `pk_live_…` token: not revoked."""
        ...
