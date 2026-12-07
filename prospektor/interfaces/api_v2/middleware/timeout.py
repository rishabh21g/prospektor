"""`PROSPEKTOR_REQUEST_TIMEOUT_SECONDS`: a request that has not begun to answer in time is `503 unavailable`.

Streams (`@route_policy(streaming=True)`) are exempt: they end by their own rules. The clock stops when
the response starts, so the work queued behind a sent response (the enqueue after a commit) still runs.
"""

import asyncio
import logging

from prospektor.interfaces.api_v2.errors import unavailable
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Message,
    Receive,
    Scope,
    Send,
    is_http,
    resources_of,
    send_error,
)
from prospektor.interfaces.api_v2.policy import resolve

logger = logging.getLogger(__name__)


class RequestTimeoutMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        seconds = resources_of(scope).settings.request_timeout_seconds if is_http(scope) else 0
        if seconds <= 0 or resolve(scope).policy.streaming:
            await self.app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                limit.reschedule(None)
            await send(message)

        try:
            async with asyncio.timeout(seconds) as limit:
                await self.app(scope, receive, watched)
        except TimeoutError:
            if started or not limit.expired():
                raise
            # The handler was cancelled: its transaction rolled back and its idempotency key was given up.
            logger.warning("%s %s gave no answer in %s s", scope.get("method"), scope.get("path"), seconds)
            await send_error(scope, receive, send, unavailable("The request took too long. Try again shortly."))
