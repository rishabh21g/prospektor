"""The session cookie and its `pk_csrf` companion: set, rotate, clear.

`__Host-pk_session` is HttpOnly, Secure, SameSite=Lax, Path=/ and has no Domain, so it belongs to
this host only. `pk_csrf` is readable by script on purpose and carries no authority by itself.
"""

from http.cookies import SimpleCookie

from starlette.responses import Response

from prospektor.core.identity.authenticator import SessionCheck
from prospektor.core.principal import Authenticator
from prospektor.interfaces.api_v2.middleware.asgi import Message, Send
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.settings import ApiSettings

CSRF_COOKIE = "pk_csrf"
DEFAULT_MAX_AGE = 30 * 86400


def _cookie(settings: ApiSettings, name: str, value: str, max_age: int, *, http_only: bool) -> str:
    jar: SimpleCookie = SimpleCookie()
    jar[name] = value
    morsel = jar[name]
    morsel["path"] = "/"
    morsel["samesite"] = "Lax"
    morsel["max-age"] = max_age
    if settings.cookie_secure:
        morsel["secure"] = True
    if http_only:
        morsel["httponly"] = True
    return morsel.OutputString()


def session_cookies(settings: ApiSettings, token: str, session_id: str, max_age: int = DEFAULT_MAX_AGE) -> list[str]:
    """The two `Set-Cookie` values of a new or rotated session."""
    csrf = csrf_token(settings.secret_bytes, session_id)
    return [
        _cookie(settings, settings.session_cookie_name, token, max_age, http_only=True),
        _cookie(settings, CSRF_COOKIE, csrf, max_age, http_only=False),
    ]


def cleared_cookies(settings: ApiSettings) -> list[str]:
    return [
        _cookie(settings, settings.session_cookie_name, "", 0, http_only=True),
        _cookie(settings, CSRF_COOKIE, "", 0, http_only=False),
    ]


def set_session(response: Response, settings: ApiSettings, token: str, session_id: str, max_age: int) -> None:
    for value in session_cookies(settings, token, session_id, max_age):
        response.headers.append("set-cookie", value)


def clear_session(response: Response, settings: ApiSettings) -> None:
    for value in cleared_cookies(settings):
        response.headers.append("set-cookie", value)


async def check_session(authenticator: Authenticator, cookie: str) -> SessionCheck:
    """Look the cookie up, letting an authenticator that can rotate the session do so."""
    check = getattr(authenticator, "check_session", None)
    if check is None:
        return SessionCheck(principal=await authenticator.session(cookie))
    return await check(cookie)


def with_session_cookies(send: Send, settings: ApiSettings, checked: SessionCheck) -> Send:
    """Add the rotated token, or clear a dead cookie, unless the route set cookies itself (a new sign-in)."""
    if checked.principal is None:
        values = cleared_cookies(settings)
    elif checked.fresh_token and checked.principal.session_id:
        values = session_cookies(settings, checked.fresh_token, checked.principal.session_id, checked.seconds_left)
    else:
        return send

    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = list(message.get("headers", []))
            if not any(name.lower() == b"set-cookie" for name, _ in headers):
                message["headers"] = headers + [(b"set-cookie", value.encode("latin-1")) for value in values]
        await send(message)

    return wrapped
