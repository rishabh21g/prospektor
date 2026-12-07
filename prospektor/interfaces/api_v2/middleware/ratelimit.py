"""Inbound limits: class by route, one take across every bucket that applies, headers, `429`.

A key or session is counted by key or user and then by org; an anonymous request by address. An
anonymous request to a class with no address limit is one that will be answered `401`, so it is
counted in the `unauthenticated` class.
"""

from prospektor.core.principal import Principal
from prospektor.core.ratelimit import Bucket, Decision, api_bucket_key
from prospektor.interfaces.api_v2.limits import EXEMPT, UNAUTHENTICATED, Limits
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Receive,
    Scope,
    Send,
    is_http,
    resources_of,
    send_error,
    state_of,
    with_headers,
)
from prospektor.interfaces.api_v2.middleware.authn import too_many
from prospektor.interfaces.api_v2.middleware.client_addr import UNKNOWN, rate_subject
from prospektor.interfaces.api_v2.policy import resolve

Applied = list[tuple[str, Bucket]]  # (scope name, bucket), narrowest first


def buckets_for(limits: Limits, limit_class: str, principal: Principal | None, address: str) -> tuple[str, Applied]:
    """The class actually counted and its buckets, narrowest first."""
    if principal is None:
        if limits.rate(limit_class, "ip") is None:
            limit_class = UNAUTHENTICATED
        subjects = [("ip", rate_subject(address))]
    else:
        subjects = [("key" if principal.kind == "api_key" else "user", principal.actor_id)]
        if principal.org_id:
            subjects.append(("org", principal.org_id))
    applied: Applied = []
    for scope_name, subject in subjects:
        rate = limits.rate(limit_class, scope_name)
        if rate is not None:
            applied.append((scope_name, Bucket(api_bucket_key(limit_class, scope_name, subject), rate)))
    return limit_class, applied


def limit_headers(applied: Applied, decision: Decision) -> dict[str, str]:
    """Values from the most restrictive bucket that applied."""
    index = decision.tightest()
    state = decision.states[index]
    return {
        "X-RateLimit-Limit": str(applied[index][1].rate.minute_limit),
        "X-RateLimit-Remaining": str(state.remaining),
        "X-RateLimit-Reset": str(-(-state.reset_ms // 1000)),
    }


class RateLimitMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope):
            await self.app(scope, receive, send)
            return
        resources = resources_of(scope)
        route_class = resolve(scope).rate_class
        if not resources.settings.rl_enabled or route_class == EXEMPT:
            await self.app(scope, receive, send)
            return
        state = state_of(scope)
        limit_class, applied = buckets_for(
            resources.limits, route_class, state.get("principal"), state.get("client_addr", UNKNOWN)
        )
        if not applied:
            await self.app(scope, receive, send)
            return
        decision = await resources.limiter.take([bucket for _, bucket in applied])
        headers = limit_headers(applied, decision)
        state["rate_limit"] = {"class": limit_class, "scope": applied[decision.tightest()][0]}
        if not decision.allowed:
            error = too_many(limit_class, applied[decision.tightest()][0], max(1, decision.retry_after_seconds))
            await send_error(scope, receive, with_headers(send, lambda: headers), error)
            return
        await self.app(scope, receive, with_headers(send, lambda: headers))
