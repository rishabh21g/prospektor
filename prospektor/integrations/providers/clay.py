"""Clay: one JSON row per lead, posted to a table's webhook.

The URL is the credential. A webhook only appends and takes a capped number of posts, so a row is
sent at most once: what cannot be known to have arrived is reported `unknown`, never sent again.
Nothing here has met Clay. Each constant marked as not yet confirmed is a conservative value,
to be replaced once confirmed against a live account.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from prospektor.crawl.fetch import GuardedTransport
from prospektor.crawl.ssrf import Guard, Resolver, UnsafeURLError, system_resolve
from prospektor.integrations.provider import (
    AccountInfo,
    AuthSpec,
    Capability,
    Credentials,
    Ctx,
    InboundEvent,
    ItemResult,
    LinkPair,
    MappingRule,
    ObjectKind,
    ObjectSpec,
    OutRecord,
    ProviderError,
    Pushed,
    RateLimit,
    TargetField,
)

# Verified, https://university.clay.com/docs/webhook-integration-guide (read 2026-10-04 and 2026-10-08).
SUBMISSION_CAP = 50_000
# Not yet confirmed against the live service: the host of the URL Clay issues is not in its documentation.
ALLOWED_HOST_SUFFIXES = ("clay.com",)
# Not yet confirmed live: community posts say 10 a second for a workspace; the push asks for half.
DEFAULT_RATE_PER_SECOND = 5.0
MAX_RATE_PER_SECOND = 10.0
# Not yet confirmed live: community posts say 100 KB a post; a larger row than this is not sent.
MAX_BODY_BYTES = 64 * 1024
# Not yet confirmed live: what Clay sends with a 429 is not documented; this is the wait without `Retry-After`.
RATE_LIMIT_WAIT_S = 10.0
# Not yet confirmed live: how Clay refuses a post over the cap is not documented.
# A refusal saying one of these is read as the cap.
CAP_REACHED_MARKERS = ("submission limit", "50,000", "50000", "limit reached", "too many submissions")
# Not yet confirmed live: the statuses of a deleted webhook or a wrong token.
GONE_STATUSES = frozenset({401, 403, 404, 410})
TIMEOUT_S = 30.0
MAX_URL_LENGTH = 2048
MAX_TOKEN_LENGTH = 1024

_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
# Headers a pasted name may not set: they would change how the request itself is read.
_RESERVED_HEADERS = frozenset({"host", "content-length", "content-type", "transfer-encoding", "connection", "cookie"})
_UNSENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)

# Lead field, JSON key, transform.
_DEFAULT_COLUMNS = (
    ("prospektor_id", "prospektor_id", "none"),
    ("name", "company_name", "none"),
    ("domain", "domain", "none"),
    ("website", "website", "none"),
    ("category", "category", "none"),
    ("primary_email", "email", "none"),
    ("email_kind", "email_kind", "none"),
    ("email_verification", "email_verification", "none"),
    ("emails", "all_emails", "join_semicolon"),
    ("primary_phone", "phone", "e164"),
    ("phones", "all_phones", "join_semicolon"),
    ("address", "address", "none"),
    ("locality", "city", "none"),
    ("region", "state", "none"),
    ("postcode", "postcode", "none"),
    ("country", "country", "none"),
    ("lat", "lat", "none"),
    ("lng", "lng", "none"),
    ("socials", "socials", "join_semicolon"),
    ("email_source", "email_source", "none"),
    ("phone_source", "phone_source", "none"),
    ("email_fetched", "data_date", "iso_date"),
    ("source", "source", "none"),
    ("confidence", "confidence", "none"),
    ("crawl_status", "crawl_status", "none"),
    ("icp_score", "score", "none"),
    ("icp_reasons", "score_reasons", "truncate:2000"),
    ("outreach_angle", "outreach_angle", "truncate:2000"),
    ("outreach_opener", "opener", "truncate:4000"),
    ("lead_url", "prospektor_url", "none"),
    ("search_id", "prospektor_search_id", "none"),
    ("synced_at", "synced_at", "none"),
)

# The row "Send a test row" posts: every default column, so the table gets them, and plainly not a lead.
TEST_ROW: dict[str, Any] = {
    "prospektor_id": "prospektor-test-row",
    "company_name": "Prospektor test row (safe to delete)",
    "domain": "example.com",
    "website": "https://example.com/",
    "category": "test",
    "email": "test@example.com",
    "email_kind": "generic",
    "source": "prospektor_test",
}


class WebhookClient(httpx.AsyncClient):
    """The client of one connection. It carries the URL: a webhook has no base path to join to."""

    webhook_url: str = ""


def account_id(url: str) -> str:
    """One connection is one table: the URL's hash names it without keeping the URL readable."""
    return hashlib.sha256(url.encode()).hexdigest()


def _host_allowed(host: str) -> bool:
    name = host.rstrip(".").lower()
    return any(name == suffix or name.endswith(f".{suffix}") for suffix in ALLOWED_HOST_SUFFIXES)


def check_format(creds: Credentials) -> str:
    """The pasted URL, if it is a Clay webhook as far as its text can say. Raises ProviderError."""
    url = (creds.webhook_url or "").strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ProviderError("invalid_value", "That is not a web address.") from None
    if not url or len(url) > MAX_URL_LENGTH or any(char.isspace() for char in url):
        raise ProviderError("invalid_value", "Paste the webhook URL exactly as Clay shows it.")
    if parts.scheme != "https":
        raise ProviderError("invalid_value", "A Clay webhook URL starts with https://.")
    if parts.username or parts.password or port not in (None, 443):
        raise ProviderError("invalid_value", "A Clay webhook URL has no user name, password or port.")
    if not parts.hostname or not _host_allowed(parts.hostname):
        raise ProviderError("invalid_value", "That address is not on clay.com. Paste the webhook URL of a Clay table.")
    header, token = creds.auth_header, creds.auth_token
    if bool(header) != bool(token):
        raise ProviderError("invalid_value", "Give the auth header's name and its token together, as Clay shows them, or neither.")
    if header and (not _HEADER_NAME.match(header) or header.lower() in _RESERVED_HEADERS):
        raise ProviderError("invalid_value", "That is not a header name Clay would ask for.")
    if token and (len(token) > MAX_TOKEN_LENGTH or not token.isprintable()):
        raise ProviderError("invalid_value", "That auth token is not one Clay would issue.")
    return url


def rate_of(settings: Mapping[str, Any]) -> float:
    """Posts a second for this call: the connection's setting, slowed by what a 429 did to the run."""
    try:
        asked = float(settings.get("rate_per_second") or DEFAULT_RATE_PER_SECOND)
        divisor = max(float(settings.get("rate_divisor") or 1), 1.0)
    except (TypeError, ValueError):
        asked, divisor = DEFAULT_RATE_PER_SECOND, 1.0
    return max(min(asked, MAX_RATE_PER_SECOND), 0.1) / divisor


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(float(response.headers["Retry-After"]), 0.0)
    except (KeyError, ValueError):
        return RATE_LIMIT_WAIT_S


def _said(response: httpx.Response) -> str:
    """What Clay answered, short and plain. The body is undocumented, so it is shown as text."""
    return " ".join(response.text.split())[:200]


def _settle(response: httpx.Response) -> ItemResult:
    """Clay's answer to one row. Raises when the row was refused for a reason outside the row."""
    status = response.status_code
    if 200 <= status < 300:
        # The body is undocumented: no row id is kept.
        return ItemResult(status="created")
    said = _said(response)
    if status == 429:
        raise ProviderError("rate_limited", "Clay asked for fewer rows a second.", retry_after=_retry_after(response))
    if 400 <= status < 500 and any(marker in said.lower() for marker in CAP_REACHED_MARKERS):
        raise ProviderError("quota_exhausted", "Clay says this webhook has taken all the rows it can. Connect a new webhook.")
    if status in GONE_STATUSES:
        raise ProviderError("auth_expired", f"Clay no longer accepts this webhook URL or its token ({status}). Paste a new one.")
    if 300 <= status < 400:
        raise ProviderError("auth_expired", "That URL answers with a redirect, which is not followed. Paste the webhook URL itself.")
    if status >= 500 or status == 408:
        raise ProviderError("target_error", f"Clay answered {status}.")
    message = f"Clay refused this row ({status}){': ' + said if said else '.'}"
    return ItemResult(status="failed", error_code="invalid_value", error_message=message[:300], retryable=False)


async def _post(http: httpx.AsyncClient, row: dict[str, Any]) -> ItemResult:
    body = json.dumps(row, separators=(",", ":"), default=str).encode()
    if len(body) > MAX_BODY_BYTES:
        message = f"This row is {len(body) // 1024} KB; rows over {MAX_BODY_BYTES // 1024} KB are not sent to Clay. Shorten a mapped field."
        return ItemResult(status="failed", error_code="invalid_value", error_message=message, retryable=False)
    url = getattr(http, "webhook_url", "")
    try:
        response = await http.post(url, content=body, headers={"Content-Type": "application/json"})
    except (*_UNSENT, UnsafeURLError) as error:
        # Nothing left this machine: safe to try again.
        raise ProviderError("network", f"Clay could not be reached: {type(error).__name__}.") from error
    except httpx.HTTPError as error:
        # Sent, and no answer: the row may be there. Not sent again.
        message = f"No answer from Clay ({type(error).__name__}): the row may or may not have arrived."
        return ItemResult(status="unknown", error_code="network", error_message=message, retryable=False)
    return _settle(response)


class Clay:
    name = "clay"
    auth = AuthSpec(kind="webhook_url")
    capabilities = frozenset({Capability.PUSH})
    limits = (RateLimit(bucket="webhook", max_requests=int(DEFAULT_RATE_PER_SECOND), window_seconds=1),)
    objects = (ObjectSpec(kind="row", batch_size=1, supports_upsert=False),)
    # A webhook only appends: a record goes to a connection once unless a run asks to resend.
    append_only = True
    # A new URL is a new table and a new counter: the connection moves to it.
    secret_is_account = True
    contact_policies = ("company_only", "row_per_email")
    default_settings: Mapping[str, Any] = {
        "contact_policy": "company_only",
        "rate_per_second": DEFAULT_RATE_PER_SECOND,
        "submissions_used": 0,
        "submission_cap": SUBMISSION_CAP,
    }

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        resolve: Resolver = system_resolve,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._transport = transport
        # The same guard as the crawler's, on the one port a webhook uses.
        self._guard = Guard(resolve=resolve, ports=(443,))
        self._sleep = sleep

    def client(self, creds: Credentials) -> httpx.AsyncClient:
        """Every request is checked again and sent to the checked address; a redirect is never followed."""
        headers = {creds.auth_header: creds.auth_token} if creds.auth_header and creds.auth_token else {}
        http = WebhookClient(
            transport=GuardedTransport(self._guard, self._transport), timeout=TIMEOUT_S, follow_redirects=False, headers=headers
        )
        http.webhook_url = (creds.webhook_url or "").strip()
        return http

    # Connection lifecycle

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        raise NotImplementedError

    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        raise NotImplementedError

    async def refresh(self, creds: Credentials) -> Credentials:
        raise NotImplementedError

    async def validate(self, creds: Credentials) -> AccountInfo:
        """A check of the URL's form and of where its host leads. Nothing is posted: a post costs a submission."""
        url = check_format(creds)
        try:
            await self._guard.check(url)
        except UnsafeURLError:
            raise ProviderError("invalid_value", "That address does not lead to Clay.") from None
        except OSError:
            raise ProviderError("network", "That address could not be found just now. Check it and try again.") from None
        return AccountInfo(id=account_id(url))

    async def send_test(self, creds: Credentials) -> None:
        """Post the sample row. Uses one of the webhook's submissions. Raises ProviderError when it is not taken."""
        async with self.client(creds) as http:
            result = await _post(http, TEST_ROW)
        if result.status != "created":
            code = "network" if result.status == "unknown" else "invalid_value"
            raise ProviderError(code, result.error_message or "Clay did not take the test row.")

    async def revoke(self, creds: Credentials) -> None:
        """Nothing to revoke at Clay: the customer deletes the webhook source there."""

    def submissions_left(self, settings: Mapping[str, Any]) -> int | None:
        """Rows this webhook may still take by our count; None with Enterprise auto-delete on."""
        if settings.get("auto_delete"):
            return None
        cap = int(settings.get("submission_cap") or SUBMISSION_CAP)
        return max(cap - int(settings.get("submissions_used") or 0), 0)

    # Mapping

    def default_mapping(self) -> list[MappingRule]:
        return [
            MappingRule(object_kind="row", target_field=key, target_label=key, source_field=source, transform=transform)
            for source, key, transform in _DEFAULT_COLUMNS
        ]

    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]:
        """Clay makes a column of any key it is sent, so these are suggestions: the default keys."""
        return [TargetField(name=key, label=key, type="string", custom=True) for _, key, _ in _DEFAULT_COLUMNS]

    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None:
        """Nothing to create: columns appear from the keys of the first row."""

    # Push

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]:
        """One POST a row, each after its share of a second. Batches of a connection run one at a
        time, so the wait here is the pace of the whole connection."""
        wait = 1.0 / rate_of(ctx.settings)
        results = []
        for record in records:
            await self._sleep(wait)
            results.append(await _post(ctx.http, record.payload))
        return results

    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]:
        raise NotImplementedError

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]:
        raise NotImplementedError

    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]:
        raise NotImplementedError
