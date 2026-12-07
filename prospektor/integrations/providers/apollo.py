"""Apollo: an account per business and a contact per usable email.

The push direction only. Apollo's bulk endpoints create and never update: a record it already holds
comes back as existing and is reported `unchanged` with `matched_existing`. A contact is attached to
its account as it is created, so there is no link step.

Nothing here has met Apollo. Each constant marked as not yet confirmed is what its documentation says
or a conservative value, to be replaced once confirmed against a live account.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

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
)
from prospektor.integrations.ratelimit import full_window

# Read 2026-10-04 and 2026-10-08:
# https://docs.apollo.io/docs/use-oauth-20-authorization-flow-to-access-apollo-user-information-partners
AUTHORIZE_URL = "https://app.apollo.io/#/oauth/authorize"
TOKEN_URL = "https://app.apollo.io/api/v1/oauth/token"
ACCESS_TOKEN_SECONDS = 30 * 24 * 60 * 60
# Not yet confirmed against the live API: the reference pages show every endpoint on this host and say a bearer token is
# accepted; the OAuth guide shows the profile read on app.apollo.io. Not tried with an OAuth token.
API = "https://api.apollo.io/api/v1"
# Not yet confirmed against the live API: the scope names on the two bulk-create reference pages on 2026-10-08. The names
# are settled when the app is registered; PROSPEKTOR_APOLLO_SCOPES replaces this list.
DEFAULT_SCOPES = ("account_bulk_create", "contacts_bulk_create")
# Not yet confirmed against the live API: the scope the field list names. Requested only when the operator adds it.
CUSTOM_FIELDS_SCOPE = "custom_fields_list"
# Not yet confirmed against the live app: where a record opens in Apollo's app. Not in its documentation.
RECORD_URL = {"company": "https://app.apollo.io/#/accounts/{id}", "contact": "https://app.apollo.io/#/contacts/{id}"}
# Verified on the bulk-create reference pages: one hundred records a request.
BATCH = 100
# https://docs.apollo.io/reference/rate-limits (read 2026-10-04 and 2026-10-08): requests a minute,
# an hour and a day on the endpoints a push uses. Not yet confirmed: the page reads as a limit for each
# endpoint; all of a push's requests are counted in one bucket here, which can only be stricter.
PLAN_LIMITS = {
    "free": (50, 200, 600),
    "basic": (200, 400, 2000),
    "professional": (200, 400, 2000),
    "organization": (200, 600, 6000),
}
# The plan is not in any answer this provider reads, so the most careful row is used until the
# customer says which plan they are on.
DEFAULT_PLAN = "free"
BUCKET = "standard"
# Not yet confirmed against the live API: the wait when Apollo answers 429 with no `retry-after`.
RATE_LIMIT_WAIT_S = 60.0
# Not yet confirmed against the live API: what Apollo answers to a refresh token that was already used.
REFUSED_GRANT_STATUSES = frozenset({400, 401})
LABEL = "Prospektor"
LABEL_FIELD = "append_label_names"
# A mapping row for a custom field names it by its label; its id in Apollo is read at push time.
CUSTOM = "custom:"
MATCHED_EXISTING = "matched_existing"
AUTH_MODES_ENV = "PROSPEKTOR_APOLLO_AUTH_MODES"
SCOPES_ENV = "PROSPEKTOR_APOLLO_SCOPES"
KEY_ACKNOWLEDGEMENT_VERSION = "apollo-key-2026-10-08"
KEY_ACKNOWLEDGEMENT_TEXT = (
    "I confirm that our agreement with Apollo allows us to use our Apollo API key in Prospektor. "
    "Apollo's terms (3(g)) restrict giving a third party access to its API, and Apollo has not said "
    "whether this use is permitted."
)

_MODALITY = {"company": "account", "contact": "contact"}
_ACCOUNT_FIELDS = (
    ("name", "Name"), ("domain", "Domain"), ("phone", "Phone"), ("raw_address", "Address"),
    ("linkedin_url", "LinkedIn URL"), ("facebook_url", "Facebook URL"), ("twitter_url", "X URL"),
    (LABEL_FIELD, "Label"),
)  # fmt: skip
_CONTACT_FIELDS = (
    ("email", "Email"), ("organization_name", "Company name"), ("phone", "Phone"),
    ("present_raw_address", "Address"), ("first_name", "First name"), ("last_name", "Last name"),
    ("title", "Title"), ("linkedin_url", "LinkedIn URL"), (LABEL_FIELD, "Label"),
)  # fmt: skip


def _standard(kind: ObjectKind, source: str, target: str, transform: str = "none", *, key: bool = False) -> MappingRule:
    """One of Apollo's own fields. What Apollo matches on is always sent; the rest go with the first push."""
    policy = "always" if key else "first_push_only"
    return MappingRule(object_kind=kind, target_field=target, source_field=source, transform=transform, write_policy=policy)


def _custom(kind: ObjectKind, source: str, label: str, transform: str = "none") -> MappingRule:
    """A custom field the customer has to create in Apollo first: off until they switch it on."""
    return MappingRule(
        object_kind=kind, target_field=f"{CUSTOM}{label}", target_label=label, source_field=source, transform=transform, enabled=False
    )


def _label(kind: ObjectKind) -> MappingRule:
    return MappingRule(object_kind=kind, target_field=LABEL_FIELD, target_label="Label", constant_value=LABEL)


def _account_mapping() -> list[MappingRule]:
    return [
        _standard("company", "name", "name", key=True),
        _standard("company", "domain", "domain", key=True),
        _standard("company", "primary_phone", "phone", "e164"),
        _standard("company", "full_address", "raw_address"),
        _standard("company", "socials", "linkedin_url", "social:linkedin"),
        _standard("company", "socials", "facebook_url", "social:facebook"),
        _standard("company", "socials", "twitter_url", "social:x"),
        _label("company"),
        _custom("company", "prospektor_id", "Prospektor ID"),
        _custom("company", "category", "Prospektor category"),
        _custom("company", "icp_score", "Prospektor score"),
        _custom("company", "primary_email", "Prospektor primary email"),
        _custom("company", "source", "Prospektor source"),
        _custom("company", "lead_url", "Prospektor URL"),
    ]


def _contact_mapping() -> list[MappingRule]:
    return [
        MappingRule(object_kind="contact", target_field="email", source_field="email", transform="lowercase"),
        _standard("contact", "name", "organization_name"),
        _standard("contact", "primary_phone", "phone", "e164"),
        _standard("contact", "full_address", "present_raw_address"),
        _label("contact"),
        _custom("contact", "prospektor_id", "Prospektor ID"),
        _custom("contact", "email_kind", "Prospektor email kind"),
        _custom("contact", "email_verification", "Prospektor email verification"),
        _custom("contact", "icp_score", "Prospektor score"),
        _custom("contact", "outreach_opener", "Prospektor opener"),
        _custom("contact", "outreach_angle", "Prospektor angle"),
    ]


def auth_modes(env: Mapping[str, str]) -> frozenset[str]:
    """`PROSPEKTOR_APOLLO_AUTH_MODES`: `oauth` unless the operator also lists `api_key`."""
    listed = {mode.strip().lower() for mode in (env.get(AUTH_MODES_ENV) or "oauth").split(",") if mode.strip()}
    return frozenset(listed & {"oauth", "api_key"}) or frozenset({"oauth"})


def scopes_from(env: Mapping[str, str]) -> tuple[str, ...]:
    """The scopes the registered app holds, when they differ from the documented names."""
    listed = tuple((env.get(SCOPES_ENV) or "").replace(",", " ").split())
    return listed or DEFAULT_SCOPES


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    return str(body.get("error") or body.get("message") or body.get("error_message") or "")[:300]


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(1.0, float(response.headers["retry-after"]))
    except (KeyError, ValueError):
        return RATE_LIMIT_WAIT_S


def _raise_for(response: httpx.Response, *, bisectable: bool = False) -> None:
    """Apollo's answer in the shared vocabulary of provider errors."""
    status = response.status_code
    if status < 400:
        return
    said = _message(response) or f"Apollo answered {status}."
    if status == 401:
        raise ProviderError("auth_expired", said)
    if status == 403:
        # A missing scope, a plan without the endpoint, or a user who may not authorise apps.
        raise ProviderError("missing_scope", said)
    if status == 429:
        raise full_window("Apollo", _retry_after(response))
    if status >= 500:
        raise ProviderError("target_error", said)
    raise ProviderError("invalid_value", said, bisectable=bisectable)


async def _send(http: httpx.AsyncClient, method: str, url: str, **options: Any) -> httpx.Response:
    try:
        return await http.request(method, url, **options)
    except httpx.HTTPError as error:
        raise ProviderError("network", f"Apollo could not be reached: {type(error).__name__}.") from error


def _domain(value: Any) -> str:
    return str(value or "").strip().lower().removeprefix("www.")


def _name(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _existing(external_id: str, kind: ObjectKind) -> ItemResult:
    return ItemResult(status="unchanged", external_id=external_id, external_url=_url(kind, external_id), error_code=MATCHED_EXISTING)


def _url(kind: ObjectKind, external_id: str) -> str:
    return RECORD_URL[kind].format(id=external_id)


def _not_returned(what: str) -> ItemResult:
    """Apollo answered with fewer records than it was sent."""
    return ItemResult(status="failed", error_code="target_error", error_message=f"Apollo did not return this {what}.", retryable=True)


class _Answer:
    """What a bulk create answered, to be matched back to what was sent: by a key, then in order."""

    def __init__(self, body: dict[str, Any], what: str, kind: ObjectKind) -> None:
        self._kind = kind
        self._left = [(item, True) for item in body.get(f"created_{what}") or ()]
        self._left += [(item, False) for item in body.get(f"existing_{what}") or ()]

    def take(self, field: str, value: str, normalise: Any) -> ItemResult | None:
        for index, (item, created) in enumerate(self._left):
            if value and item.get("id") and normalise(item.get(field)) == value:
                del self._left[index]
                external_id = str(item["id"])
                if created:
                    return ItemResult(status="created", external_id=external_id, external_url=_url(self._kind, external_id))
                return _existing(external_id, self._kind)
        return None


class Apollo:
    name = "apollo"
    capabilities = frozenset({Capability.PUSH})
    limits = tuple(
        RateLimit(bucket=BUCKET, max_requests=most, window_seconds=seconds)
        for most, seconds in zip(PLAN_LIMITS[DEFAULT_PLAN], (60, 3600, 86400), strict=True)
    )
    objects = (
        # `supports_upsert` is the answer for most records; `resendable` gives it record by record.
        ObjectSpec(kind="company", batch_size=BATCH, supports_upsert=True),
        ObjectSpec(kind="contact", batch_size=BATCH, supports_upsert=True),
    )

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        scopes: tuple[str, ...] = DEFAULT_SCOPES,
        key_mode: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._transport = transport
        self.auth = AuthSpec(kind="oauth2", authorize_url=AUTHORIZE_URL, scopes=scopes)
        # The pasted-key mode: built, and offered only when the operator switches it on.
        self.key_auth = (
            AuthSpec(
                kind="api_key", needs_acknowledgement=True,
                acknowledgement_version=KEY_ACKNOWLEDGEMENT_VERSION, acknowledgement_text=KEY_ACKNOWLEDGEMENT_TEXT,
            )  # fmt: skip
            if key_mode
            else None
        )

    def client(self, creds: Credentials) -> httpx.AsyncClient:
        """The client of one connection: Apollo's API host only, a pasted key or the access token on every request."""
        headers = {"x-api-key": creds.api_key} if creds.api_key else {"Authorization": f"Bearer {creds.access_token}"}
        return httpx.AsyncClient(base_url=API, transport=self._transport, timeout=30.0, follow_redirects=False, headers=headers)

    # Connection lifecycle

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        # Apollo's consent page is a route of its web app: the query follows the fragment.
        query = {
            "client_id": self._client_id, "redirect_uri": redirect_uri, "response_type": "code",
            "scope": " ".join(self.auth.scopes), "state": state,
        }  # fmt: skip
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def _token(self, form: dict[str, str]) -> Credentials:
        secret = {"client_id": self._client_id, "client_secret": self._client_secret}
        async with httpx.AsyncClient(transport=self._transport, timeout=20.0, follow_redirects=False) as http:
            response = await _send(http, "POST", TOKEN_URL, data=form | secret)
        if response.status_code in REFUSED_GRANT_STATUSES:
            # The code or the refresh token was used already, or the customer removed the app.
            raise ProviderError("auth_expired", _message(response) or "Apollo refused the grant.")
        _raise_for(response)
        body = response.json()
        return Credentials(
            access_token=body["access_token"],
            # Apollo revokes the old pair on every refresh: the new refresh token is the only one that works.
            refresh_token=body.get("refresh_token") or form.get("refresh_token"),
            token_type=body.get("token_type", "Bearer"),
            expires_at=datetime.now(UTC) + timedelta(seconds=int(body.get("expires_in") or ACCESS_TOKEN_SECONDS)),
        )

    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        return await self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    async def refresh(self, creds: Credentials) -> Credentials:
        return await self._token({"grant_type": "refresh_token", "refresh_token": creds.refresh_token or ""})

    async def validate(self, creds: Credentials) -> AccountInfo:
        """The profile of whoever the credential belongs to: free of charge, and it names the team."""
        async with self.client(creds) as http:
            response = await _send(http, "GET", "/users/api_profile")
        _raise_for(response)
        body = response.json()
        team = body.get("team_id") or body.get("id")
        if not team:
            raise ProviderError("target_error", "Apollo did not say which account this is.")
        return AccountInfo(id=str(team), name=body.get("email") or None)

    async def revoke(self, creds: Credentials) -> None:
        """Apollo documents no revoke endpoint: the customer removes the app in Apollo's settings."""

    # Limits

    def limits_for(self, settings: Mapping[str, Any]) -> tuple[RateLimit, ...]:
        """The plan's row of `PLAN_LIMITS`. A plan this table does not know is counted as the free one."""
        plan = PLAN_LIMITS.get(str(settings.get("plan") or DEFAULT_PLAN).lower(), PLAN_LIMITS[DEFAULT_PLAN])
        return tuple(RateLimit(bucket=BUCKET, max_requests=most, window_seconds=seconds) for most, seconds in zip(plan, (60, 3600, 86400), strict=True))

    # Mapping

    def default_mapping(self) -> list[MappingRule]:
        return _account_mapping() + _contact_mapping()

    async def _custom_fields(self, ctx: Ctx, kind: ObjectKind) -> dict[str, tuple[str, str]]:
        """Label to (id, type) of the customer's custom fields. Empty when Apollo will not list them:
        not yet confirmed live, the endpoint is documented and has not been called."""
        try:
            response = await _send(ctx.http, "GET", "/fields", params={"source": "custom"})
            _raise_for(response)
        except ProviderError as refused:
            if refused.unsent or refused.code in ("auth_expired", "network", "target_error"):
                raise
            return {}
        body = response.json()
        listed = body.get("fields") if isinstance(body, dict) else body
        return {
            _name(field.get("label")): (str(field["id"]), str(field.get("type") or "string"))
            for field in listed or ()
            if isinstance(field, dict) and field.get("id") and field.get("modality") == _MODALITY[kind]
        }

    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]:
        own = [TargetField(name=name, label=label, type="string") for name, label in (_ACCOUNT_FIELDS if kind == "company" else _CONTACT_FIELDS)]
        custom = await self._custom_fields(ctx, kind)
        return own + [TargetField(name=f"{CUSTOM}{label}", label=label, type=type_, custom=True) for label, (_, type_) in sorted(custom.items())]

    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None:
        """Nothing to create: no custom field is made in the customer's Apollo."""

    # Push

    def resendable(self, kind: ObjectKind, record: OutRecord) -> bool:
        """Whether a record a dead worker may have sent can go again. An account with no domain is
        created with no matching at all, so a second send would be a second account."""
        return kind != "company" or bool(record.linked_id) or bool(_domain(record.payload.get("domain")))

    async def _body(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord], extra: dict[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
        """Each record as Apollo takes it, and the labels of the request. A custom field Apollo does
        not list is left out, never sent under a guessed id."""
        uses_custom = any(key.startswith(CUSTOM) for record in records for key in record.payload)
        ids = await self._custom_fields(ctx, kind) if uses_custom else {}
        labels: list[str] = []
        objects = []
        for record in records:
            sent: dict[str, Any] = {}
            custom: dict[str, Any] = {}
            for field, value in record.payload.items():
                if field == LABEL_FIELD:
                    labels += [label for label in str(value).split(";") if label.strip() and label.strip() not in labels]
                elif field.startswith(CUSTOM):
                    known = ids.get(_name(field.removeprefix(CUSTOM)))
                    if known is not None:
                        custom[known[0]] = value
                else:
                    sent[field] = value
            if custom:
                sent["typed_custom_fields"] = custom
            if record.record_key in extra:
                sent["account_id"] = extra[record.record_key]
            objects.append(sent)
        return objects, [label.strip() for label in labels]

    async def _create(
        self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord], *, dedupe: bool, parents: dict[str, str] | None = None
    ) -> _Answer:
        what = "accounts" if kind == "company" else "contacts"
        objects, labels = await self._body(ctx, kind, records, parents or {})
        body: dict[str, Any] = {what: objects, "run_dedupe": dedupe}
        if labels:
            body[LABEL_FIELD] = labels
        response = await _send(ctx.http, "POST", f"/{what}/bulk_create", json=body)
        _raise_for(response, bisectable=len(records) > 1)
        answered = response.json()
        return _Answer(answered if isinstance(answered, dict) else {}, what, kind)

    async def _accounts(self, ctx: Ctx, records: list[OutRecord]) -> dict[int, ItemResult]:
        results: dict[int, ItemResult] = {}
        by_domain: dict[str, list[int]] = {}
        nameless: list[int] = []
        for index, record in enumerate(records):
            domain = _domain(record.payload.get("domain"))
            if domain:
                by_domain.setdefault(domain, []).append(index)
            else:
                nameless.append(index)
        # The matched request goes first: if the second is refused, sending this one again is harmless.
        if by_domain:
            first = [indexes[0] for indexes in by_domain.values()]
            answer = await self._create(ctx, "company", [records[index] for index in first], dedupe=True)
            for domain, indexes in by_domain.items():
                record = records[indexes[0]]
                # Apollo also matches on the name, so an existing account may come back under another domain.
                found = answer.take("domain", domain, _domain) or answer.take("name", _name(record.payload.get("name")), _name)
                results[indexes[0]] = found or _not_returned("account")
                for branch in indexes[1:]:
                    # Branches of one business share its domain, and Apollo holds one account for a domain.
                    results[branch] = _existing(found.external_id, "company") if found and found.external_id else _not_returned("account")
        if nameless:
            # No domain: Apollo would match on the name alone, so it is told to match on nothing.
            answer = await self._create(ctx, "company", [records[index] for index in nameless], dedupe=False)
            for index in nameless:
                results[index] = answer.take("name", _name(records[index].payload.get("name")), _name) or _not_returned("account")
        return results

    async def _contacts(self, ctx: Ctx, records: list[OutRecord]) -> dict[int, ItemResult]:
        results: dict[int, ItemResult] = {}
        by_email: dict[str, list[int]] = {}
        for index, record in enumerate(records):
            if not record.parent_id:
                # Created without its account, a contact could never be attached: bulk create does not update.
                results[index] = ItemResult(
                    status="failed", error_code="missing_required", retryable=True,
                    error_message="Its account was not written to Apollo, so the contact was held back.",
                )  # fmt: skip
                continue
            by_email.setdefault(str(record.payload.get("email") or record.object_key).lower(), []).append(index)
        if by_email:
            first = [records[indexes[0]] for indexes in by_email.values()]
            parents = {record.record_key: record.parent_id or "" for record in first}
            answer = await self._create(ctx, "contact", first, dedupe=True, parents=parents)
            for email, indexes in by_email.items():
                found = answer.take("email", email, lambda value: str(value or "").lower())
                results[indexes[0]] = found or _not_returned("contact")
                for shared in indexes[1:]:
                    # One shared inbox for several branches is one contact, on the first branch's account.
                    results[shared] = _existing(found.external_id, "contact") if found and found.external_id else _not_returned("contact")
        return results

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]:
        """One result a record, in order. A record an earlier push wrote is not sent: Apollo would
        return it unchanged, and an account with no domain would be created a second time."""
        results: dict[int, ItemResult] = {
            index: _existing(record.linked_id, kind) for index, record in enumerate(records) if record.linked_id
        }
        fresh = [index for index in range(len(records)) if index not in results]
        if fresh:
            create = self._accounts if kind == "company" else self._contacts
            written = await create(ctx, [records[index] for index in fresh])
            results |= {fresh[position]: result for position, result in written.items()}
        return [results[index] for index in range(len(records))]

    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]:
        """The link is the contact's `account_id`, set when it was created."""
        return [ItemResult(status="unchanged") for _ in pairs]

    # Inbound: Apollo sends nothing back in this design.

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]:
        raise NotImplementedError

    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]:
        raise NotImplementedError
