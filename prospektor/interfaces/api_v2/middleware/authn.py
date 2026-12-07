"""Cookie or key -> `Principal`, or anonymous. The look-ups themselves are the `Authenticator`'s.

A key that is not valid is refused here with `401`, throttled by address. A cookie that is not valid
leaves the request anonymous, so signing in again with a stale cookie still works; routes that need
a principal answer `401` themselves.
"""

from http.cookies import CookieError, SimpleCookie

from prospektor.core.ratelimit import Bucket, api_bucket_key
from prospektor.interfaces.api_v2.cookies import check_session, with_session_cookies
from prospektor.interfaces.api_v2.errors import ApiError, unauthenticated
from prospektor.interfaces.api_v2.limits import UNAUTHENTICATED
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Receive,
    Scope,
    Send,
    headers_of,
    is_http,
    resources_of,
    send_error,
    state_of,
)
from prospektor.interfaces.api_v2.middleware.client_addr import UNKNOWN, rate_subject
from prospektor.interfaces.api_v2.resources import Resources

_BEARER = "bearer "


def sent_key(authorization: str | None, x_api_key: str | None) -> str | None:
    """`Authorization: Bearer …`, or `X-API-Key`, accepted so Clay's header field works."""
    if authorization and authorization[: len(_BEARER)].lower() == _BEARER:
        return authorization[len(_BEARER) :].strip() or None
    return (x_api_key or "").strip() or None


def sent_cookie(header: str | None, name: str) -> str | None:
    if not header:
        return None
    try:
        morsel = SimpleCookie(header).get(name)
    except CookieError:
        return None
    return morsel.value if morsel and morsel.value else None


def too_many(limit_class: str, scope_name: str, retry_after: int) -> ApiError:
    return ApiError(
        429,
        "rate_limited",
        f"Too many requests. Try again in {retry_after} seconds.",
        details={"class": limit_class, "scope": scope_name, "retry_after": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


async def refuse_unauthenticated(resources: Resources, address: str) -> ApiError:
    """The `401` for a bad key, or `429` once this address has sent too many."""
    rate = resources.limits.rate(UNAUTHENTICATED, "ip")
    if resources.settings.rl_enabled and rate is not None:
        key = api_bucket_key(UNAUTHENTICATED, "ip", rate_subject(address))
        decision = await resources.limiter.take([Bucket(key, rate)])
        if not decision.allowed:
            return too_many(UNAUTHENTICATED, "ip", decision.retry_after_seconds)
    return unauthenticated("The API key is not valid.", key_sent=True)


class AuthenticationMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope):
            await self.app(scope, receive, send)
            return
        resources = resources_of(scope)
        state = state_of(scope)
        headers = headers_of(scope)
        state["principal"] = None
        # When both are sent the key is used and the cookie ignored.
        key = sent_key(headers.get("authorization"), headers.get("x-api-key"))
        if key is not None:
            principal = await resources.authenticator.api_key(key)
            if principal is None:
                error = await refuse_unauthenticated(resources, state.get("client_addr", UNKNOWN))
                await send_error(scope, receive, send, error)
                return
            state["principal"] = principal
        else:
            cookie = sent_cookie(headers.get("cookie"), resources.settings.session_cookie_name)
            if cookie is not None:
                checked = await check_session(resources.authenticator, cookie)
                state["principal"] = checked.principal
                state["stale_session"] = checked.principal is None
                # A rotated session's new token, or the clearing of a dead cookie, rides on the response.
                send = with_session_cookies(send, resources.settings, checked)
        await self.app(scope, receive, send)
