"""The links an account flow hands out, and the one rule for a path a browser is sent back to. Pure."""

from urllib.parse import quote, urlsplit

PAGES = {"verify_email": "/verify-email", "reset_password": "/reset-password", "invite": "/invite"}


def link(origin: str, template: str, secret: str) -> str:
    """`https://WEB_HOST/reset-password?token=…`."""
    return f"{origin.rstrip('/')}{PAGES[template]}?token={quote(secret, safe='')}"


def return_path(value: str | None, default: str = "/app") -> str:
    """A path on our own origin, or `default`, against open redirects.

    Refused: another scheme or host, `//host` and `/\\host`, which browsers read as a host, and
    control characters.
    """
    if not value or not value.startswith("/") or value[1:2] in ("/", "\\"):
        return default
    if any(ord(char) < 0x20 or char == "\\" for char in value):
        return default
    parts = urlsplit(value)
    return default if parts.scheme or parts.netloc else value
