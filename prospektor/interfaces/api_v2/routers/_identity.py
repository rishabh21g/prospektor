"""What the account routers share: the services, the caller's address, errors and `SessionInfo`."""

from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from ipaddress import ip_address
from typing import Annotated, Any

from fastapi import Depends, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.identity import Client, Identity, IdentityError, SignedIn, actions
from prospektor.core.identity import errors as refused
from prospektor.core.principal import Principal
from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.cookies import set_session
from prospektor.interfaces.api_v2.deps import Access, get_resources, optional_principal
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.middleware.client_addr import UNKNOWN, rate_subject
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.schemas.auth import SessionInfo

STATUS = {
    "invalid_credentials": 401,
    "forbidden": 403,
    "email_not_verified": 403,
    "invitation_email_mismatch": 403,
    "signup_closed": 403,
    "not_found": 404,
    "conflict": 409,
    "email_taken": 409,
    "org_already_claimed": 409,
    "last_owner": 409,
    "validation_failed": 422,
    "weak_password": 422,
    "invalid_token": 422,
    "rate_limited": 429,
    "account_locked": 429,
    "feature_unavailable": 503,
    "busy": 503,
}


def api_error(error: IdentityError) -> ApiError:
    """The API v2 answer for what an account service refused."""
    status = STATUS.get(error.code, 400)
    if isinstance(error, refused.Throttled):
        headers = {"Retry-After": str(error.retry_after)}
        return ApiError(status, error.code, error.message, details={"retry_after": error.retry_after}, headers=headers)
    if isinstance(error, refused.Invalid):
        return ApiError(status, error.code, error.message, fields={error.field: error.problem})
    if isinstance(error, refused.EmailUnavailable):
        return ApiError(status, error.code, error.message, details={"feature": "email"})
    return ApiError(status, error.code, error.message)


class IdentityRoute(APIRoute):
    """Turns an `IdentityError` from a service into the error envelope, for every route of a router."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def translating(request: Request) -> Response:
            try:
                return await handler(request)
            except IdentityError as error:
                raise api_error(error) from error

        return translating


def get_identity(request: Request) -> Identity:
    identity = get_resources(request).identity
    if identity is None:
        raise ApiError(503, "unavailable", "Accounts are not available on this server.")
    return identity


Accounts = Annotated[Identity, Depends(get_identity)]
Shared = Annotated[Resources, Depends(get_resources)]


def client_of(request: Request) -> Client:
    address = getattr(request.state, "client_addr", None) or UNKNOWN
    try:
        stored = str(ip_address(address))
    except ValueError:
        stored = None
    return Client(
        address=stored,
        subject=rate_subject(address),
        user_agent=(request.headers.get("user-agent") or "")[:400] or None,
        request_id=getattr(request.state, "request_id", None),
    )


Caller = Annotated[Client, Depends(client_of)]


def session_or_none(request: Request) -> Principal | None:
    """`S`, access "any", for sign-out: a cookie that is already dead is not an error."""
    principal = optional_principal(request)
    if principal is not None and principal.kind == "api_key":
        raise ApiError(403, "session_required", "This endpoint needs a signed-in user, not an API key.")
    return principal


session_or_none.access = Access()  # type: ignore[attr-defined]


@asynccontextmanager
async def transaction(resources: Resources, org_id: str | None = None) -> AsyncIterator[AsyncSession]:
    """A transaction opened after a password was checked, so no connection waits on Argon2."""
    async with resources.sessions() as session, session.begin():
        if org_id is not None:
            await set_org(session, org_id)
        yield session


async def session_body(db: AsyncSession, resources: Resources, principal: Principal) -> SessionInfo:
    info = await actions.session_info(db, principal)
    token = csrf_token(resources.settings.secret_bytes, principal.session_id or "")
    admin = resources.settings.is_platform_admin(info.user.email, info.user.email_verified)
    return SessionInfo(**info.model_dump(), csrf_token=token, is_platform_admin=admin)


async def signed_in_body(resources: Resources, response: Response, signed: SignedIn) -> SessionInfo:
    """After sign-up, sign-in or a reset: set both cookies and answer with the new session."""
    principal = await resources.authenticator.session(signed.token)
    if principal is None:
        raise ApiError(401, "unauthenticated", "The session could not be started.")
    identity = resources.identity
    max_age = identity.settings.cookie_max_age if identity else 0
    set_session(response, resources.settings, signed.token, signed.session_id, max_age)
    async with transaction(resources) as db:
        return await session_body(db, resources, principal)
