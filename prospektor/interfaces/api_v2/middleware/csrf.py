"""CSRF for writes authenticated by the session cookie: Origin, token, content type.

A key is never sent by a browser on its own, so key requests skip all of it. A write with no session
yet (`origin_check` in the route's policy) gets the Origin and content-type checks only.
"""

import base64
import hashlib
import hmac

from starlette.datastructures import Headers

from prospektor.interfaces.api_v2.errors import ApiError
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
from prospektor.interfaces.api_v2.policy import SAFE_METHODS, resolve

TOKEN_HEADER = "X-CSRF-Token"


def csrf_token(secret: bytes, session_id: str) -> str:
    """`base64url(HMAC-SHA256(secret, "csrf:" + session.id))`: what `SessionInfo.csrf_token` and `pk_csrf` carry."""
    digest = hmac.new(secret, f"csrf:{session_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def origin_allowed(headers: Headers, origin: str) -> bool:
    sent = headers.get("origin")
    if sent is not None:
        return sent.rstrip("/") == origin
    # `same-site` is refused: on a shared parent domain, other people's hosts are same-site.
    return headers.get("sec-fetch-site") == "same-origin"


def content_type_allowed(headers: Headers, upload: bool) -> bool:
    content_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    if not content_type:
        return headers.get("content-length", "0") == "0" and "transfer-encoding" not in headers
    return content_type == "application/json" or (upload and content_type == "multipart/form-data")


def _failed(reason: str) -> ApiError:
    return ApiError(403, "csrf_failed", "This request did not come from the Prospektor app.", details={"reason": reason})


class CsrfMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope) or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        principal = state_of(scope).get("principal")
        policy = resolve(scope).policy
        by_session = principal is not None and principal.kind == "user"
        if by_session or (principal is None and policy.origin_check):
            settings = resources_of(scope).settings
            headers = headers_of(scope)
            reason = None
            if not origin_allowed(headers, settings.origin):
                reason = "origin"
            elif not content_type_allowed(headers, policy.upload):
                reason = "content_type"
            elif by_session:
                expected = csrf_token(settings.secret_bytes, principal.session_id or "")
                if not hmac.compare_digest(headers.get(TOKEN_HEADER, "").encode(), expected.encode()):
                    reason = "token"
            if reason:
                await send_error(scope, receive, send, _failed(reason))
                return
        await self.app(scope, receive, send)
