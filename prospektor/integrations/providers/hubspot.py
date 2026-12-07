"""HubSpot: companies, a contact per usable email, and the link between them.

OAuth only. Companies are upserted on the custom unique property `prospektor_id`, contacts on `email`.
Adoption of an existing company by domain is not built: it waits until the search is checked against a live account.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx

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
    WebhookRejected,
)

API = "https://api.hubapi.com"
AUTHORIZE_URL = "https://app.hubspot.com/oauth/authorize"
GROUP = "prospektor"
BATCH = 100
ASSOCIATION_BATCH = 2000
MAX_SIGNED_AGE_S = 300
MAX_EVENT_AGE = timedelta(hours=24)
OPT_OUT_SCOPE = "communication_preferences.read"
POLL_CONCURRENCY = 8

_OBJECT = {"company": "companies", "contact": "contacts"}
_ID_PROPERTY = {"company": "prospektor_id", "contact": "email"}
_RECORD_PATH = {"company": "company", "contact": "contact"}
_FIELD_TYPE = {
    "string": ("string", "text"),
    "text": ("string", "textarea"),
    "number": ("number", "number"),
    "date": ("date", "date"),
    "datetime": ("datetime", "date"),
    "enum": ("enumeration", "select"),
}
_EVENTS = {
    "contact.privacyDeletion": ("privacy_deletion", "contact"),
    "contact.deletion": ("deletion", "contact"),
    "contact.merge": ("merge", "contact"),
    "company.deletion": ("deletion", "company"),
    "company.merge": ("merge", "company"),
}
_EMAIL_KINDS = ("generic", "personal", "other")
_VERIFICATIONS = ("ok", "catch_all", "invalid", "disposable", "unknown")


def _own(
    kind: ObjectKind, source: str, target: str, type_: str = "string", transform: str = "none",
    label: str | None = None, options: tuple[str, ...] = (),
) -> MappingRule:  # fmt: skip
    """A property Prospektor creates and writes on every push."""
    return MappingRule(
        object_kind=kind, target_field=target, source_field=source, target_type=type_, transform=transform,
        create_in_target=True, options=options,
        target_label=label or target.removeprefix("prospektor_").replace("_", " ").capitalize(),
    )  # fmt: skip


def _standard(kind: ObjectKind, source: str, target: str, transform: str = "none") -> MappingRule:
    """One of HubSpot's own properties: written once, so a later correction in HubSpot stays."""
    return MappingRule(object_kind=kind, target_field=target, source_field=source, transform=transform, write_policy="first_push_only")


def _company_mapping() -> list[MappingRule]:
    return [
        _own("company", "prospektor_id", "prospektor_id", label="Prospektor ID"),
        _standard("company", "name", "name"),
        _standard("company", "domain", "domain"),
        _standard("company", "website", "website"),
        _standard("company", "primary_phone", "phone", "e164"),
        _standard("company", "address", "address"),
        _standard("company", "locality", "city"),
        _standard("company", "region", "state"),
        _standard("company", "postcode", "zip"),
        _standard("company", "country", "country"),
        _own("company", "category", "prospektor_category"),
        _own("company", "primary_email", "prospektor_primary_email"),
        _own("company", "email_kind", "prospektor_email_kind", "enum", options=_EMAIL_KINDS),
        _own("company", "email_verification", "prospektor_email_verification", "enum", options=_VERIFICATIONS),
        _own("company", "emails", "prospektor_emails", transform="join_semicolon"),
        _own("company", "phones", "prospektor_phones", transform="join_semicolon"),
        _own("company", "email_source", "prospektor_email_source"),
        _own("company", "phone_source", "prospektor_phone_source"),
        _own("company", "email_fetched", "prospektor_data_date", "date", "iso_date"),
        _own("company", "socials", "prospektor_socials", transform="join_semicolon"),
        _own("company", "source", "prospektor_source"),
        _own("company", "confidence", "prospektor_confidence", "number"),
        _own("company", "crawl_status", "prospektor_crawl_status"),
        _own("company", "icp_score", "prospektor_score", "number"),
        _own("company", "icp_reasons", "prospektor_score_reasons", "text", "join_semicolon"),
        _own("company", "outreach_angle", "prospektor_outreach_angle", "text"),
        _own("company", "outreach_opener", "prospektor_opener", "text"),
        _own("company", "lat", "prospektor_lat", "number"),
        _own("company", "lng", "prospektor_lng", "number"),
        _own("company", "lead_url", "prospektor_lead_url"),
        _own("company", "search_id", "prospektor_search_id"),
        _own("company", "synced_at", "prospektor_synced_at", "datetime", "epoch_ms"),
    ]


def _contact_mapping() -> list[MappingRule]:
    return [
        MappingRule(object_kind="contact", target_field="email", source_field="email", transform="lowercase"),
        _standard("contact", "name", "company"),
        _standard("contact", "primary_phone", "phone", "e164"),
        _standard("contact", "website", "website"),
        _standard("contact", "locality", "city"),
        _standard("contact", "region", "state"),
        _standard("contact", "postcode", "zip"),
        _standard("contact", "country", "country"),
        _own("contact", "prospektor_id", "prospektor_id", label="Prospektor ID"),
        _own("contact", "email_kind", "prospektor_email_kind", "enum", options=_EMAIL_KINDS),
        _own("contact", "email_verification", "prospektor_email_verification", "enum", options=_VERIFICATIONS),
        _own("contact", "email_source", "prospektor_email_source"),
        _own("contact", "icp_score", "prospektor_score", "number"),
        _own("contact", "outreach_opener", "prospektor_opener", "text"),
        _own("contact", "outreach_angle", "prospektor_outreach_angle", "text"),
        _own("contact", "lead_url", "prospektor_lead_url"),
    ]


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message") or "")[:300]
    except (ValueError, AttributeError):
        return ""


def _raise_for(response: httpx.Response, *, bisectable: bool = False) -> None:
    """HubSpot's answer in the shared vocabulary."""
    status = response.status_code
    if status < 400:
        return
    said = _message(response) or f"HubSpot answered {status}."
    if status == 401:
        raise ProviderError("auth_expired", said)
    if status == 403:
        raise ProviderError("missing_scope", said)
    if status == 429:
        raise ProviderError("rate_limited", said, retry_after=_retry_after(response))
    if status >= 500:
        raise ProviderError("target_error", said)
    raise ProviderError("invalid_value", said, bisectable=bisectable)


async def _send(http: httpx.AsyncClient, method: str, url: str, **options: Any) -> httpx.Response:
    try:
        return await http.request(method, url, **options)
    except httpx.HTTPError as error:
        raise ProviderError("network", f"HubSpot could not be reached: {type(error).__name__}.") from error


def _failed(error: dict[str, Any]) -> ItemResult:
    category = str(error.get("category") or "")
    code = "duplicate_conflict" if category == "CONFLICT" else "not_found" if category == "OBJECT_NOT_FOUND" else "invalid_value"
    return ItemResult(status="failed", error_code=code, error_message=str(error.get("message") or "")[:300], retryable=False)


class HubSpot:
    name = "hubspot"
    auth = AuthSpec(
        kind="oauth2",
        authorize_url=AUTHORIZE_URL,
        scopes=(
            "crm.objects.companies.read", "crm.objects.companies.write", "crm.objects.contacts.read",
            "crm.objects.contacts.write", "crm.schemas.companies.write", "crm.schemas.contacts.write",
        ),  # fmt: skip
        optional_scopes=(OPT_OUT_SCOPE,),
        pull_scopes=(OPT_OUT_SCOPE,),
    )
    capabilities = frozenset({Capability.PUSH, Capability.INBOUND_WEBHOOK, Capability.PULL})
    limits = (RateLimit(bucket="api", max_requests=110, window_seconds=10, rolling=True),)
    objects = (
        ObjectSpec(kind="company", batch_size=BATCH, supports_upsert=True),
        ObjectSpec(kind="contact", batch_size=BATCH, supports_upsert=True),
    )

    def __init__(self, client_id: str, client_secret: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._transport = transport

    def _http(self) -> httpx.AsyncClient:
        """For the calls made before a connection exists. Redirects are never followed."""
        return httpx.AsyncClient(base_url=API, transport=self._transport, timeout=20.0, follow_redirects=False)

    def client(self, creds: Credentials) -> httpx.AsyncClient:
        """The client of one connection: HubSpot's host only, the access token on every request."""
        headers = {"Authorization": f"Bearer {creds.access_token}"}
        return httpx.AsyncClient(base_url=API, transport=self._transport, timeout=30.0, follow_redirects=False, headers=headers)

    # Connection lifecycle

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        query = {"client_id": self._client_id, "redirect_uri": redirect_uri, "scope": " ".join(self.auth.scopes), "state": state}
        if self.auth.optional_scopes:
            query["optional_scope"] = " ".join(self.auth.optional_scopes)
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def _token(self, form: dict[str, str]) -> Credentials:
        secret = {"client_id": self._client_id, "client_secret": self._client_secret}
        async with self._http() as http:
            response = await _send(http, "POST", "/oauth/v3/token", data=form | secret)
        if response.status_code == 400:
            # `invalid_grant`: the code was used, or the customer removed the app.
            raise ProviderError("auth_expired", _message(response) or "HubSpot refused the grant.")
        _raise_for(response)
        body = response.json()
        return Credentials(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token") or form.get("refresh_token"),
            token_type=body.get("token_type", "bearer"),
            expires_at=datetime.now(UTC) + timedelta(seconds=int(body.get("expires_in", 1800))),
        )

    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        return await self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    async def refresh(self, creds: Credentials) -> Credentials:
        return await self._token({"grant_type": "refresh_token", "refresh_token": creds.refresh_token or ""})

    async def validate(self, creds: Credentials) -> AccountInfo:
        async with self._http() as http:
            response = await _send(http, "GET", f"/oauth/v1/access-tokens/{creds.access_token}")
        _raise_for(response)
        body = response.json()
        return AccountInfo(id=str(body["hub_id"]), name=body.get("hub_domain"), scopes=tuple(body.get("scopes") or ()))

    async def revoke(self, creds: Credentials) -> None:
        if not creds.refresh_token:
            return
        async with self._http() as http:
            response = await _send(http, "DELETE", f"/oauth/v1/refresh-tokens/{creds.refresh_token}")
        if response.status_code != 404:
            _raise_for(response)

    # Mapping

    def default_mapping(self) -> list[MappingRule]:
        return _company_mapping() + _contact_mapping()

    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]:
        response = await _send(ctx.http, "GET", f"/crm/v3/properties/{_OBJECT[kind]}")
        _raise_for(response)
        return [
            TargetField(
                name=field["name"],
                label=field.get("label") or field["name"],
                type=field.get("type", "string"),
                custom=not field.get("hubspotDefined", False),
                read_only=bool((field.get("modificationMetadata") or {}).get("readOnlyValue", False)),
                options=tuple(str(option["value"]) for option in field.get("options") or ()) or None,
            )
            for field in response.json().get("results", [])
        ]

    async def _group(self, ctx: Ctx, kind: ObjectKind) -> str | None:
        """Our property group, or None to let the properties fall into the object's default one."""
        body = {"name": GROUP, "label": "Prospektor"}
        response = await _send(ctx.http, "POST", f"/crm/v3/properties/{_OBJECT[kind]}/groups", json=body)
        return GROUP if response.status_code in (200, 201, 409) else None

    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None:
        """Create the custom properties a mapping needs. A property that exists is left as it is."""
        for kind in ("company", "contact"):
            wanted = [rule for rule in mapping if rule.object_kind == kind and rule.create_in_target and rule.enabled]
            if not wanted:
                continue
            group = await self._group(ctx, kind) or f"{_RECORD_PATH[kind]}information"
            for rule in wanted:
                type_, field_type = _FIELD_TYPE.get(rule.target_type, _FIELD_TYPE["string"])
                body: dict[str, Any] = {
                    "name": rule.target_field,
                    "label": rule.target_label or rule.target_field,
                    "groupName": group,
                    "type": type_,
                    "fieldType": field_type,
                }
                if kind == "company" and rule.target_field == _ID_PROPERTY["company"]:
                    body["hasUniqueValue"] = True
                if rule.options:
                    body["options"] = [{"label": option, "value": option} for option in rule.options]
                response = await _send(ctx.http, "POST", f"/crm/v3/properties/{_OBJECT[kind]}", json=body)
                if response.status_code == 409:
                    continue
                if response.status_code == 400 and "unique" in _message(response).lower():
                    raise ProviderError("quota_exhausted", "HubSpot allows ten unique properties on companies; free one.")
                _raise_for(response)

    # Push

    def _url(self, ctx: Ctx, kind: ObjectKind, external_id: str) -> str | None:
        return f"https://app.hubspot.com/contacts/{ctx.account_id}/{_RECORD_PATH[kind]}/{external_id}" if ctx.account_id else None

    async def _not_ours(self, ctx: Ctx, records: list[OutRecord]) -> set[str]:
        """Emails of contacts that already exist and were not made by Prospektor: their own fields stay."""
        body = {
            "idProperty": "email",
            "properties": ["email", "prospektor_id"],
            "inputs": [{"id": record.object_key} for record in records],
        }
        response = await _send(ctx.http, "POST", "/crm/v3/objects/contacts/batch/read", json=body)
        _raise_for(response)
        found = response.json().get("results", [])
        return {
            str(item["properties"].get("email") or "").lower()
            for item in found
            if not (item.get("properties") or {}).get("prospektor_id")
        }

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]:
        if not records:
            return []
        id_property = _ID_PROPERTY[kind]
        not_ours = await self._not_ours(ctx, records) if kind == "contact" else set()
        inputs = [
            {
                "id": _key(kind, record),
                "idProperty": id_property,
                "properties": record.own_payload if _key(kind, record) in not_ours else record.payload,
            }
            for record in records
        ]
        response = await _send(ctx.http, "POST", f"/crm/v3/objects/{_OBJECT[kind]}/batch/upsert", json={"inputs": inputs})
        _raise_for(response, bisectable=len(records) > 1)
        body = response.json()
        written = {str((item.get("properties") or {}).get(id_property) or "").lower(): item for item in body.get("results", [])}
        errors = body.get("errors") or []
        results = []
        for record in records:
            item = written.get(_key(kind, record).lower())
            if item is not None:
                status = "created" if item.get("new") else "updated"
                results.append(ItemResult(status=status, external_id=str(item["id"]), external_url=self._url(ctx, kind, str(item["id"]))))
            else:
                results.append(_failed(_error_for(errors, _key(kind, record))))
        return results

    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]:
        results: list[ItemResult] = []
        for start in range(0, len(pairs), ASSOCIATION_BATCH):
            chunk = pairs[start : start + ASSOCIATION_BATCH]
            body = {"inputs": [{"from": {"id": pair.contact_id}, "to": {"id": pair.company_id}} for pair in chunk]}
            path = "/crm/associations/2026-09/contact/company/batch/associate/default"
            response = await _send(ctx.http, "POST", path, json=body)
            _raise_for(response, bisectable=len(chunk) > 1)
            results.extend(ItemResult(status="created") for _ in chunk)
        return results

    # Inbound

    def _signed(self, headers: Mapping[str, str], body: bytes, url: str) -> None:
        """HubSpot's v3 signature when it is sent, else its v1. Raises WebhookRejected."""
        sent = {name.lower(): value for name, value in headers.items()}
        v3 = sent.get("x-hubspot-signature-v3")
        if v3 is not None:
            stamp = sent.get("x-hubspot-request-timestamp", "")
            if not stamp.isdigit() or abs(time.time() * 1000 - int(stamp)) > MAX_SIGNED_AGE_S * 1000:
                raise WebhookRejected("stale timestamp")
            signed = b"POST" + url.encode() + body + stamp.encode()
            expected = base64.b64encode(hmac.new(self._client_secret.encode(), signed, hashlib.sha256).digest()).decode()
            if not hmac.compare_digest(expected, v3):
                raise WebhookRejected("signature")
            return
        v1 = sent.get("x-hubspot-signature")
        expected = hashlib.sha256(self._client_secret.encode() + body).hexdigest()
        if v1 is None or not hmac.compare_digest(expected, v1):
            raise WebhookRejected("signature")

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]:
        self._signed(headers, body, url)
        try:
            sent = json.loads(body)
        except ValueError:
            raise WebhookRejected("body") from None
        oldest = datetime.now(UTC) - MAX_EVENT_AGE
        events = []
        for item in sent if isinstance(sent, list) else []:
            known = _EVENTS.get(str(item.get("subscriptionType")))
            if known is None or "eventId" not in item or "objectId" not in item:
                continue
            occurred = datetime.fromtimestamp(int(item["occurredAt"]) / 1000, UTC) if item.get("occurredAt") else None
            if occurred is not None and occurred < oldest:
                continue
            merged = item.get("primaryObjectId") if known[0] == "merge" else None
            events.append(
                InboundEvent(
                    event_id=str(item["eventId"]), account_id=str(item.get("portalId", "")), kind=known[0],
                    object_kind=known[1], external_id=str(item["objectId"]),
                    merged_into=str(merged) if merged is not None else None, occurred_at=occurred,
                )  # fmt: skip
            )
        return events

    async def _opted_out(self, ctx: Ctx, email: str, slots: asyncio.Semaphore) -> bool:
        """Whether this address has opted out of any of the account's email subscription types."""
        async with slots:
            path = f"/communication-preferences/v4/statuses/{quote(email, safe='')}"
            response = await _send(ctx.http, "GET", path, params={"channel": "EMAIL"})
        if response.status_code == 404:
            return False
        _raise_for(response)
        return any(result.get("status") == "UNSUBSCRIBED" for result in response.json().get("results") or ())

    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]:
        """The contacts that have unsubscribed, one status read each: the batch read needs Marketing Hub Enterprise."""
        slots = asyncio.Semaphore(POLL_CONCURRENCY)
        opted_out = await asyncio.gather(*(self._opted_out(ctx, contact.object_key, slots) for contact in contacts))
        return [
            InboundEvent(
                event_id=f"optout:{contact.external_id}", account_id=ctx.account_id or "", kind="unsubscribe",
                object_kind="contact", external_id=contact.external_id,
            )  # fmt: skip
            for contact, out in zip(contacts, opted_out, strict=True)
            if out
        ]


def _key(kind: ObjectKind, record: OutRecord) -> str:
    return record.record_key if kind == "company" else record.object_key


def _error_for(errors: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """The multi-status error that names this record, else a plain refusal."""
    for error in errors:
        if key in json.dumps(error.get("context") or {}) or key in str(error.get("message") or ""):
            return error
    return {"message": "HubSpot did not write this record."}
