"""Email hygiene: placeholder filtering and generic/personal tagging."""

import re

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,}")
# `logo@2x.png` and friends are assets, not addresses.
_ASSET_SUFFIX_RE = re.compile(r"\.(png|jpe?g|svg|webp|gif|avif|css|js)$")

# Form placeholders and error-reporting endpoints that look like addresses.
_PLACEHOLDER_LOCALS = {
    "you", "your", "yourname", "your.name", "your-name", "your.email", "youremail", "name", "firstname",
    "first.last", "email", "mail", "user", "username", "example", "test", "someone", "john", "jane",
    "johndoe", "janedoe", "john.doe", "jane.doe", "john.smith",
}  # fmt: skip
_PLACEHOLDER_DOMAIN_RE = re.compile(
    r"^(?:(?:your)?domain\.com|example\.(?:com|org|net)|email\.com|your(?:company|domain|site|email)\.[a-z.]+"
    r"|company\.com|test\.com|.*\bsentry\.io|.*\bwixpress\.com|sentry\..+)$"
)

FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
    "yahoo.com.au", "yahoo.co.uk", "yahoo.co.in", "icloud.com", "me.com", "aol.com", "proton.me",
    "protonmail.com", "gmx.de", "gmx.net", "web.de", "t-online.de", "bigpond.com", "bigpond.net.au",
    "optusnet.com.au", "tpg.com.au", "iinet.net.au", "btinternet.com", "uol.com.br", "rediffmail.com",
}  # fmt: skip

_GENERIC_LOCALS = {
    "info", "contact", "contactus", "hello", "hi", "admin", "reception", "office", "enquiries", "enquiry",
    "inquiries", "inquiry", "mail", "email", "sales", "support", "bookings", "booking", "appointments",
    "team", "help", "service", "services", "customerservice", "care", "accounts", "billing", "marketing",
    "hr", "jobs", "careers", "feedback", "welcome", "general", "practice", "clinic", "frontdesk",
    "kontakt", "contato", "contacto", "recepcion", "praxis", "post",
}  # fmt: skip
_PERSONAL_RE = re.compile(r"(?:dr[._-]?)?[a-z]+[._][a-z]+")


def is_placeholder(email: str) -> bool:
    local, _, domain = email.lower().partition("@")
    return local in _PLACEHOLDER_LOCALS or bool(_PLACEHOLDER_DOMAIN_RE.match(domain))


def clean_email(candidate: str) -> str | None:
    """A lowercased, plausible address, or None for assets and placeholders."""
    email = candidate.strip().strip(".").lower()
    if not EMAIL_RE.fullmatch(email) or _ASSET_SUFFIX_RE.search(email) or is_placeholder(email):
        return None
    return email


def email_domain(email: str) -> str:
    return email.rpartition("@")[2]


def email_kind(email: str) -> str:
    """generic (info@, reception@), personal (jane.smith@) or other."""
    local = email.partition("@")[0]
    if local in _GENERIC_LOCALS:
        return "generic"
    if _PERSONAL_RE.fullmatch(local):
        return "personal"
    return "other"
