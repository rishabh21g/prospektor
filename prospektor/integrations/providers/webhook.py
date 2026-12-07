"""A generic webhook: one signed JSON object per lead, POSTed to a URL the customer pastes.

The target for Zapier, n8n, Make and anything else that takes a webhook. The payload is the stable
schema `prospektor.lead.v1` (docs/integrations/webhooks.md). With a signing secret, each request
carries `X-Prospektor-Timestamp` and `X-Prospektor-Signature: sha256=<hex>`, the HMAC-SHA256 of
`<timestamp>.<body>`. `Idempotency-Key` is the same for every attempt at one delivery, so a receiver
that keeps it drops a repeat. The URL is checked like a crawled one: no private address, no redirect.
"""

import asyncio
import hashlib
import hmac
import json
import math
import time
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
)  # fmt: skip
from prospektor.integrations.providers.clay import WebhookClient, account_id, rate_of

NAME = "webhook"
SCHEMA = "prospektor.lead.v1"
SIGNATURE_HEADER = "X-Prospektor-Signature"
TIMESTAMP_HEADER = "X-Prospektor-Timestamp"
IDEMPOTENCY_HEADER = "Idempotency-Key"
DEFAULT_RATE_PER_SECOND = 5.0
TIMEOUT_S = 30.0
MAX_URL_LENGTH = 2048
MAX_SECRET_LENGTH = 1024
MAX_BODY_BYTES = 256 * 1024
# Tries of one delivery before the batch is handed back to the run's own backoff.
ATTEMPTS = 3
BACKOFF_S = (1.0, 4.0)
MAX_RETRY_AFTER_S = 30.0
GONE_STATUSES = frozenset({401, 403, 404, 410})
VOLATILE_KEYS = frozenset({"synced_at"})  # the default mapping's key for the push time
_UNSENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
_RESERVED_HEADERS = frozenset(
    {"host", "content-length", "content-type", "transfer-encoding", "connection", "cookie",
     SIGNATURE_HEADER.lower(), TIMESTAMP_HEADER.lower(), IDEMPOTENCY_HEADER.lower()}
)  # fmt: skip

# Lead field, JSON key: the schema, in its order. Its keys only ever gain members (docs/integrations/webhooks.md).
COLUMNS = (
    ("prospektor_id", "id"), ("lead_id", "lead_id"), ("search_id", "search_id"), ("lead_url", "url"),
    ("name", "name"), ("category", "category"), ("website", "website"), ("domain", "domain"),
    ("full_address", "address"), ("address", "street"), ("locality", "locality"), ("region", "region"),
    ("postcode", "postcode"), ("country", "country"), ("lat", "lat"), ("lng", "lng"),
    ("primary_phone", "phone"), ("phones", "phones"), ("primary_email", "email"), ("emails", "emails"),
    ("email_kind", "email_kind"), ("email_verification", "email_verification"), ("email_mx", "email_mx"),
    ("email_source", "email_source"), ("phone_source", "phone_source"), ("email_fetched", "email_fetched"),
    ("phone_fetched", "phone_fetched"), ("socials", "socials"), ("source", "source"), ("confidence", "confidence"),
    ("crawl_status", "crawl_status"), ("icp_score", "icp_score"), ("icp_reasons", "icp_reasons"),
    ("outreach_angle", "outreach_angle"), ("outreach_opener", "outreach_opener"), ("synced_at", "synced_at"),
)  # fmt: skip

TEST_ROW: dict[str, Any] = {
    "schema": SCHEMA, "test": True, "id": "prospektor-test-row", "name": "Prospektor test row (safe to delete)",
    "category": "test", "website": "https://example.com/", "domain": "example.com", "email": "test@example.com",
}  # fmt: skip


def check_format(creds: Credentials) -> str:
    """The pasted URL and secret, if their text holds. Raises ProviderError."""
    url = (creds.webhook_url or "").strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ProviderError("invalid_value", "That is not a web address.") from None
    if not url or len(url) > MAX_URL_LENGTH or any(char.isspace() for char in url):
        raise ProviderError("invalid_value", "Paste the webhook URL exactly as your tool shows it.")
    if parts.scheme != "https" or not parts.hostname:
        raise ProviderError("invalid_value", "A webhook URL starts with https://.")
    if parts.username or parts.password or port not in (None, 443):
        raise ProviderError("invalid_value", "A webhook URL has no user name, password or port.")
    header, secret = creds.auth_header, creds.auth_token
    if header and not secret:
        raise ProviderError("invalid_value", "A header name needs its token.")
    if header and (
        len(header) > 64 or not header.isascii() or not header.replace("-", "").isalnum()
        or header.lower() in _RESERVED_HEADERS
    ):  # fmt: skip
        raise ProviderError("invalid_value", "That is not a header name a webhook would ask for.")
    # A token sent in a header must be ASCII: httpx cannot encode anything else there.
    if secret and (len(secret) > MAX_SECRET_LENGTH or not secret.isprintable() or (header and not secret.isascii())):
        raise ProviderError("invalid_value", "That signing secret is too long or holds characters that cannot be sent.")
    return url


def signature(secret: str, timestamp: str, body: bytes) -> str:
    """`sha256=<hex>`: HMAC-SHA256 over `<timestamp>.<body>` with the connection's secret."""
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def body_of(payload: Mapping[str, Any]) -> bytes:
    return json.dumps({"schema": SCHEMA, **payload}, separators=(",", ":"), default=str).encode()


def idempotency_key(payload: Mapping[str, Any]) -> str:
    """SHA-256 of the body without `synced_at`, which the run rebuilds on each of its own retries."""
    lasting = {key: value for key, value in payload.items() if key not in VOLATILE_KEYS}
    return hashlib.sha256(body_of(lasting)).hexdigest()[:40]


class WebhookTarget(WebhookClient):
    """The client of one connection: its URL and the secret its requests are signed with."""

    secret: str | None = None


def _retry_after(response: httpx.Response) -> float | None:
    try:
        seconds = float(response.headers["Retry-After"])
    except KeyError, ValueError:
        return None
    # `nan` passes float() and would reach asyncio.sleep, which refuses it.
    return None if math.isnan(seconds) else min(max(seconds, 0.0), MAX_RETRY_AFTER_S)


def _refused(response: httpx.Response) -> ItemResult:
    status = response.status_code
    if status in GONE_STATUSES:
        raise ProviderError("auth_expired", f"The webhook no longer takes posts ({status}). Paste its URL again.")
    if 300 <= status < 400:
        raise ProviderError(
            "auth_expired", "That URL answers with a redirect, which is not followed. Paste the webhook URL itself."
        )
    said = " ".join(response.text.split())[:200]
    message = f"The webhook refused this lead ({status}){': ' + said if said else '.'}"
    return ItemResult(status="failed", error_code="invalid_value", error_message=message[:300], retryable=False)


class Webhook:
    name = NAME
    auth = AuthSpec(kind="webhook_url")
    capabilities = frozenset({Capability.PUSH})
    limits = (RateLimit(bucket="webhook", max_requests=int(DEFAULT_RATE_PER_SECOND), window_seconds=1),)
    objects = (ObjectSpec(kind="row", batch_size=1, supports_upsert=False),)
    secret_is_account = True
    contact_policies = ("company_only", "row_per_email")
    default_settings: Mapping[str, Any] = {"contact_policy": "company_only", "rate_per_second": DEFAULT_RATE_PER_SECOND}

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        resolve: Resolver = system_resolve,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._transport = transport
        self._guard = Guard(resolve=resolve, ports=(443,))  # the crawler's SSRF guard
        self._sleep = sleep
        self._clock = clock

    def client(self, creds: Credentials) -> httpx.AsyncClient:
        """Every request is checked again and sent to the checked address; a redirect is never followed."""
        headers = {creds.auth_header: creds.auth_token} if creds.auth_header and creds.auth_token else {}
        http = WebhookTarget(
            transport=GuardedTransport(self._guard, self._transport), timeout=TIMEOUT_S, follow_redirects=False,
            headers=headers,
        )  # fmt: skip
        http.webhook_url = (creds.webhook_url or "").strip()
        http.secret = creds.auth_token or None
        return http

    # Connection lifecycle

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        raise NotImplementedError

    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        raise NotImplementedError

    async def refresh(self, creds: Credentials) -> Credentials:
        raise NotImplementedError

    async def validate(self, creds: Credentials) -> AccountInfo:
        """The URL's form and where its host leads. Nothing is posted until a test or a push."""
        url = check_format(creds)
        try:
            await self._guard.check(url)
        except UnsafeURLError:
            raise ProviderError("invalid_value", "That address is not one Prospektor may post to.") from None
        except OSError:
            raise ProviderError("network", "That address could not be found just now. Check it and try again.") from None
        return AccountInfo(id=account_id(url))

    async def send_test(self, creds: Credentials) -> None:
        """Post the sample lead, `"test": true`. Raises ProviderError when it is not taken."""
        async with self.client(creds) as http:
            result = await self._deliver(http, body_of(TEST_ROW), idempotency_key(TEST_ROW))
        if result.status != "created":
            raise ProviderError("invalid_value", result.error_message or "The webhook did not take the test lead.")

    async def revoke(self, creds: Credentials) -> None:
        """Nothing to revoke: the customer deletes the webhook in their own tool."""

    def resendable(self, kind: ObjectKind, out: OutRecord) -> bool:
        """A delivery may go again: the receiver drops a repeat by `Idempotency-Key` or by `id`."""
        return True

    # Mapping

    def default_mapping(self) -> list[MappingRule]:
        return [
            MappingRule(object_kind="row", target_field=key, target_label=key, source_field=source) for source, key in COLUMNS
        ]

    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]:
        return [TargetField(name=key, label=key, type="string", custom=True) for _, key in COLUMNS]

    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None:
        """Nothing to create: a webhook takes whatever keys it is sent."""

    # Push

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]:
        """One signed POST a lead, each after its share of a second."""
        wait = 1.0 / rate_of(ctx.settings)
        results = []
        for record in records:
            await self._sleep(wait)
            results.append(await self._deliver(ctx.http, body_of(record.payload), idempotency_key(record.payload)))
        return results

    async def _deliver(self, http: httpx.AsyncClient, body: bytes, key: str) -> ItemResult:
        """One delivery: tried again on a 5xx, a 429 or a connection that failed, then handed back."""
        if len(body) > MAX_BODY_BYTES:
            message = f"This lead is {len(body) // 1024} KB; leads over {MAX_BODY_BYTES // 1024} KB are not sent."
            return ItemResult(status="failed", error_code="invalid_value", error_message=message, retryable=False)
        error: ProviderError | None = None
        for attempt in range(ATTEMPTS):
            if attempt:
                await self._sleep((error.retry_after if error and error.retry_after else None) or BACKOFF_S[attempt - 1])
            try:
                response = await http.post(getattr(http, "webhook_url", ""), content=body, headers=self._headers(http, body, key))
            except (*_UNSENT, UnsafeURLError) as failed:
                error = ProviderError("network", f"The webhook could not be reached: {type(failed).__name__}.", unsent=True)
                continue
            except httpx.HTTPError as failed:
                error = ProviderError("network", f"No answer from the webhook ({type(failed).__name__}).")
                continue
            if response.status_code == 429:
                error = ProviderError(
                    "rate_limited", "The webhook asked for fewer posts a second.", retry_after=_retry_after(response)
                )
                continue
            if response.status_code >= 500 or response.status_code == 408:
                error = ProviderError("target_error", f"The webhook answered {response.status_code}.")
                continue
            if 200 <= response.status_code < 300:
                return ItemResult(status="created")
            return _refused(response)
        raise error or ProviderError("target_error", "The webhook did not take the lead.")

    def _headers(self, http: httpx.AsyncClient, body: bytes, key: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json", IDEMPOTENCY_HEADER: key, "User-Agent": "Prospektor-Webhook/1"}
        secret = getattr(http, "secret", None)
        if secret:
            timestamp = str(int(self._clock()))
            headers |= {TIMESTAMP_HEADER: timestamp, SIGNATURE_HEADER: signature(secret, timestamp, body)}
        return headers

    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]:
        raise NotImplementedError

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]:
        raise NotImplementedError

    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]:
        raise NotImplementedError
