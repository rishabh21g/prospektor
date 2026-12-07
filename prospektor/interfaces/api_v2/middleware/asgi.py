"""Small helpers the middleware share: request state, headers, and sending the error envelope."""

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from starlette.datastructures import Headers

from prospektor.interfaces.api_v2.errors import ApiError, request_id_of
from prospektor.interfaces.api_v2.resources import Resources

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]


def is_http(scope: Scope) -> bool:
    return scope["type"] == "http"


def state_of(scope: Scope) -> dict[str, Any]:
    """What `request.state` reads. One dict per request, shared by every layer."""
    return scope.setdefault("state", {})


def resources_of(scope: Scope) -> Resources:
    return scope["app"].state.resources


def headers_of(scope: Scope) -> Headers:
    return Headers(scope=scope)


async def send_error(scope: Scope, receive: Receive, send: Send, error: ApiError) -> None:
    await error.response(request_id_of(scope))(scope, receive, send)


def with_headers(send: Send, extra: Callable[[], dict[str, str]]) -> Send:
    """Add headers to the response when it starts, without replacing ones the app set itself."""

    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            present = {name.lower() for name, _ in message.get("headers", [])}
            added = [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in extra().items()
                if name.lower().encode("latin-1") not in present
            ]
            message["headers"] = [*message.get("headers", []), *added]
        await send(message)

    return wrapped
