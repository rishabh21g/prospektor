"""What a route tells the middleware about itself, and how the middleware finds it before routing.

Declared with `@route_policy(...)` under the route decorator, so it sits next to the access rule.
"""

import re
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi.routing import iter_route_contexts
from starlette.routing import compile_path

API_PREFIX = "/api/v2"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ATTRIBUTE = "__pk_route_policy__"

Endpoint = TypeVar("Endpoint", bound=Callable[..., Any])


@dataclass(frozen=True)
class RoutePolicy:
    # None: `read` for GET, HEAD and OPTIONS, `write` otherwise.
    rate_class: str | None = None
    # Honours `Idempotency-Key`: the endpoints marked (I) in API v2.
    idempotent: bool = False
    # A write with no session yet (sign-up, sign-in, reset, invitation accept): Origin and content type are checked.
    origin_check: bool = False
    # Takes `multipart/form-data` up to the upload limit instead of 1 MB of JSON.
    upload: bool = False
    # Answers with a stream, which ends by its own rules: the request timeout does not apply.
    streaming: bool = False


DEFAULT_POLICY = RoutePolicy()


def route_policy(
    *,
    rate_class: str | None = None,
    idempotent: bool = False,
    origin_check: bool = False,
    upload: bool = False,
    streaming: bool = False,
) -> Callable[[Endpoint], Endpoint]:
    policy = RoutePolicy(rate_class, idempotent, origin_check, upload, streaming)

    def mark(endpoint: Endpoint) -> Endpoint:
        setattr(endpoint, _ATTRIBUTE, policy)
        return endpoint

    return mark


@dataclass(frozen=True)
class Resolved:
    """`template` is the route as declared (`/searches/{search_id}`), None when nothing matched."""

    method: str
    template: str | None
    policy: RoutePolicy

    @property
    def rate_class(self) -> str:
        if self.policy.rate_class:
            return self.policy.rate_class
        return "read" if self.method in SAFE_METHODS else "write"

    @property
    def name(self) -> str:
        """The `route` of an idempotency row and of the request log: `POST /searches`."""
        return f"{self.method} {self.template or '(unmatched)'}"


def resolve(scope: MutableMapping[str, Any]) -> Resolved:
    """Match the request against the app's routes once; later middleware reuse the answer."""
    state = scope.setdefault("state", {})
    if "route" not in state:
        state["route"] = _match(scope)
    return state["route"]


@dataclass(frozen=True)
class _Entry:
    pattern: re.Pattern[str]
    methods: frozenset[str] | None
    template: str
    policy: RoutePolicy


def _table(app: Any) -> list[_Entry]:
    """Every route with its full path, compiled once. Routers are mounted before the app serves."""
    table: list[_Entry] | None = getattr(app.state, "pk_route_table", None)
    if table is None:
        table = []
        for route in iter_route_contexts(app.router.routes):
            if not route.path or route.endpoint is None:
                continue
            pattern, _, _ = compile_path(route.path)
            policy = getattr(route.endpoint, _ATTRIBUTE, DEFAULT_POLICY)
            methods = frozenset(route.methods) if route.methods else None
            table.append(_Entry(pattern, methods, route.path.removeprefix(API_PREFIX) or "/", policy))
        app.state.pk_route_table = table
    return table


def _match(scope: MutableMapping[str, Any]) -> Resolved:
    method = scope.get("method", "GET")
    path, root = scope["path"], scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root) :]
    for entry in _table(scope["app"]):
        if entry.pattern.match(path) and (entry.methods is None or method in entry.methods):
            return Resolved(method, entry.template, entry.policy)
    return Resolved(method, None, DEFAULT_POLICY)
