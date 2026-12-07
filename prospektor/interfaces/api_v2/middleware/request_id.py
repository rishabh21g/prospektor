"""`X-Request-Id` in and out, bound to the log context.

Outermost, so it also turns a crash into `500 internal` and a database outage into `503 unavailable`.
"""

import logging
import re
from contextvars import ContextVar

from ulid import ULID

from prospektor.interfaces.api_v2.errors import from_unhandled, is_outage
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Message,
    Receive,
    Scope,
    Send,
    headers_of,
    is_http,
    send_error,
    state_of,
)

logger = logging.getLogger(__name__)

HEADER = "X-Request-Id"
_ACCEPTED = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")

# Read by log filters and by tasks spawned while handling the request.
current_request_id: ContextVar[str] = ContextVar("pk_request_id", default="")


def new_request_id() -> str:
    return f"req_{ULID()}"


class RequestIdMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope):
            await self.app(scope, receive, send)
            return
        sent = headers_of(scope).get(HEADER, "")
        request_id = sent if _ACCEPTED.fullmatch(sent) else new_request_id()
        state_of(scope)["request_id"] = request_id
        token = current_request_id.set(request_id)
        started = False

        async def tagged(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = [(name, value) for name, value in message.get("headers", []) if name.lower() != b"x-request-id"]
                message["headers"] = [*headers, (b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, tagged)
        except Exception as error:
            if is_outage(error):
                logger.error("Postgres failed %s %s: %s", scope.get("method"), scope.get("path"), type(error).__name__)
            else:
                logger.exception("Unhandled error in %s %s", scope.get("method"), scope.get("path"))
            if started:
                raise
            await send_error(scope, receive, tagged, from_unhandled(error))
        finally:
            current_request_id.reset(token)
