"""Block detection for fetched pages.

A 200 that is really a bot wall counts as blocked, so the fetcher can retry it
with browser impersonation. A 200 that is an empty JavaScript shell is not a
block, but is worth loading in a real browser when that tier is enabled.
"""

import re

# Structural fingerprints of a challenge page; they never appear in ordinary prose.
_STRONG_WALL_MARKERS = (
    b"cf-browser-verification",
    b"cf-challenge",
    b'id="challenge-form"',
    b'id="challenge-running"',
    b"checking your browser before accessing",
    b"attention required! | cloudflare",
    b"px-captcha",
    b"perimeterx",
    b"captcha-delivery.com",
    b"ddos protection by",
    b"please enable cookies and reload",
    b"enable javascript and cookies to continue",
    b"/.well-known/sgcaptcha/",
)
# Generic phrases that also occur in real content, so they only count on a short page.
_WEAK_WALL_MARKERS = (
    b"captcha",
    b"are you a robot",
    b"verify you are human",
    b"verifying you are human",
    b"access denied",
    b"detected unusual traffic",
)
_WEAK_WALL_MAX_BODY = 15_000
_BLOCK_STATUSES = {401, 403, 407, 429, 503}


def block_reason(status: int, body: bytes) -> str | None:
    """Why a response is a block rather than a page, or None if it is a page."""
    if status in _BLOCK_STATUSES:
        return f"status_{status}"
    # SiteGround serves its captcha redirect with a 202.
    if status not in (200, 202):
        return None
    head = body[:20_000].lower()
    if any(marker in head for marker in _STRONG_WALL_MARKERS):
        return "bot_wall"
    if len(body) <= _WEAK_WALL_MAX_BODY and any(marker in head for marker in _WEAK_WALL_MARKERS):
        return "bot_wall"
    return None


_TAG_RE = re.compile(r"<[^>]+>")
# Markup that renders no visible text; stripped so an inline bundle can't pass for content.
_NONVISIBLE_RE = re.compile(r"(?is)<(script|style|noscript|template|svg)\b[^>]*>.*?</\1>")
# An empty client-render mount (React/Vue/Next/Gatsby/Nuxt).
_EMPTY_MOUNT_RE = re.compile(r'(?is)<div[^>]*\bid=["\'](?:root|app|__next|___gatsby|__nuxt)["\'][^>]*>\s*</div>')
_SHELL_TEXT_CHARS = 800
_SHELL_BODY_CHARS = 40_000
_THIN_TEXT_CHARS = 80
_RENDER_SIGNAL_MIN_CODE = 1500
_RENDER_SIGNAL_CODE_TEXT_RATIO = 3


def _visible_text_len(html: str) -> int:
    return len(" ".join(_TAG_RE.sub(" ", _NONVISIBLE_RE.sub(" ", html)).split()))


def has_client_render_signal(html: str) -> bool:
    """Whether the page ships an empty SPA mount, or far more code than visible text."""
    if _EMPTY_MOUNT_RE.search(html):
        return True
    code = len(html) - len(_NONVISIBLE_RE.sub(" ", html))
    return code >= _RENDER_SIGNAL_MIN_CODE and code > _visible_text_len(html) * _RENDER_SIGNAL_CODE_TEXT_RATIO


def is_js_shell(html: str) -> bool:
    """Whether a 200 page only has content once its JavaScript runs.

    Conservative: any page with a screenful of visible text is a page, whatever it ships.
    """
    text = _visible_text_len(html)
    if text >= _SHELL_TEXT_CHARS:
        return False
    if len(html) > _SHELL_BODY_CHARS or _EMPTY_MOUNT_RE.search(html):
        return True
    return text < _THIN_TEXT_CHARS and has_client_render_signal(html)
