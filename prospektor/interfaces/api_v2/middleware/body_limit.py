"""Request body size: 1 MB, or 10 MB on an upload route. Checked before authentication."""

from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Message,
    Receive,
    Scope,
    Send,
    headers_of,
    is_http,
    resources_of,
    send_error,
)
from prospektor.interfaces.api_v2.policy import resolve


class _BodyTooLarge(Exception):
    pass


def _too_large(limit: int) -> ApiError:
    return ApiError(
        413, "payload_too_large", f"The request body is larger than {limit} bytes.", details={"max_bytes": limit}
    )


class BodyLimitMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope):
            await self.app(scope, receive, send)
            return
        settings = resources_of(scope).settings
        limit = settings.upload_body_max_bytes if resolve(scope).policy.upload else settings.json_body_max_bytes
        declared = headers_of(scope).get("content-length")
        if declared is not None:
            if not declared.isdigit():
                await send_error(scope, receive, send, ApiError(400, "bad_request", "Content-Length is not a number."))
                return
            if int(declared) > limit:
                await send_error(scope, receive, send, _too_large(limit))
                return
        received = 0
        exceeded = False
        started = False

        # A body sent in chunks declares no length, so it is counted as it arrives.
        async def counted() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _BodyTooLarge
            return message

        # The framework answers a failed body read with its own 400; that answer is replaced by the 413.
        async def tracked(message: Message) -> None:
            nonlocal started
            if exceeded and not started:
                return
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except _BodyTooLarge:
            if started:
                raise
        if exceeded and not started:
            await send_error(scope, receive, send, _too_large(limit))
