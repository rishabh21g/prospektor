"""Response security headers: nosniff, no framing, no caching of authenticated answers, HSTS in prod."""

from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Receive,
    Scope,
    Send,
    is_http,
    resources_of,
    state_of,
    with_headers,
)

_ONE_YEAR = 365 * 24 * 3600


class SecurityHeadersMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope):
            await self.app(scope, receive, send)
            return
        production = resources_of(scope).settings.env == "prod"

        def headers() -> dict[str, str]:
            extra = {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "frame-ancestors 'none'",
            }
            if state_of(scope).get("principal") is not None:
                extra["Cache-Control"] = "no-store"
            if production:
                extra["Strict-Transport-Security"] = f"max-age={_ONE_YEAR}; includeSubDomains"
            return extra

        await self.app(scope, receive, with_headers(send, headers))
