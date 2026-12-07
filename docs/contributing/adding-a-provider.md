---
title: Adding a provider
description: The four extension points for third-party services, what each interface looks like, where to register it, and how to test it.
---

Prospektor talks to third-party services through four small interfaces. Each provider is one module
that implements one of them, plus one line where it is registered. This page covers each: an email
finder, an email verifier, a discovery or enrichment source, and a push target.

| You are adding | Interface | Register in |
| --- | --- | --- |
| An email finder | `EmailFinder` in `prospektor/pipeline/finding.py` | `PROVIDERS` in `prospektor/sources/finders.py` |
| An email verifier | `Verifier` in `prospektor/verify/provider.py` | `PROVIDERS` in `prospektor/verify/chain.py` |
| A discovery or enrichment source | `LiveConnector` in `prospektor/sources/base.py`, with a `SourceSpec` | `catalogue()` in `prospektor/sources/registry.py` |
| A push target (CRM, sheet, webhook) | `Provider` in `prospektor/integrations/provider.py` | `providers()` in `prospektor/integrations/registry.py` |

## Rules for every provider

- **Keys come from the environment.** A provider key is `PROSPEKTOR_<NAME>_API_KEY`, and the name
  without the prefix is accepted as a fallback (`provider_key()` in `prospektor/core/keys.py`). An
  empty value reads as unset.
- **No network in tests.** Every provider takes its HTTP client or transport from the caller, so a
  test hands it an `httpx.MockTransport` that answers with the vendor's documented responses.
- **Errors say what to do next.** Distinguish a refused key (stop asking) from a transient failure
  (retry later). Each interface has its own exception types for this, listed below.
- **Never log a key or a raw vendor error body.** Error text from a vendor can echo the request.
- **Declare the price.** The `auto` order of finders and verifiers is cheapest first, by the
  declared US dollars per 1,000 lookups.

When the provider is in, wire its key through to the places that read it:

| File | What to add |
| --- | --- |
| `.env.example` | The key, with a one-line comment. |
| `compose.yml` | The key in the `environment` of the service that calls the provider (`worker-enrich` for finders and verifiers, `worker-search` and `api` for discovery sources). |
| `deploy/services/<service>.env.example` | The same key for that service. |
| `.mcp.json` | Both the prefixed and the unprefixed name, for finders and verifiers (the MCP server uses them). |
| `docs/` | A section in [email finders](../providers/email-finders.md), [verifiers](../providers/verifiers.md), [discovery sources](../providers/discovery-sources.md) or the [integrations](../integrations/index.md) pages, and the variable in [configuration](../self-hosting/configuration.md). |

## An email finder

A finder returns the addresses a provider already knows for a domain. It never builds addresses
from a pattern; that is `pattern_guess`, a separate step that only runs when named.

```python
class EmailFinder(Protocol):
    name: str

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]: ...
```

`CallContext` (in `prospektor/sources/base.py`) carries the `httpx.AsyncClient` to use (`ctx.http`),
the request budget and a deadline. Return one `ContactValue` per address, with `source` set to the
finder's name, `fetched_at` set to today, and `kind` set to `generic` or `personal`.

A finder also carries a `spec: SourceSpec` (see [a discovery source](#a-discovery-or-enrichment-source)
for the fields). Its `cost.usd_per_1000` sets where it sits in the `auto` order, and its `rate_limit`
sets how fast the worker calls it. `prospektor/sources/live/anymailfinder.py` is a complete, short
example:

```python
SPEC = SourceSpec(
    name="anymailfinder",
    kind="live",
    capabilities=frozenset({Capability.FIND_EMAIL}),
    provides=frozenset({Provides.EMAIL}),
    credential=CredentialSpec(scope="platform", env_var="PROSPEKTOR_ANYMAILFINDER_API_KEY"),
    cost=CostModel(unit="lookup", usd_per_1000=Decimal("8"), billed_to="platform"),
    rate_limit=RateLimit(requests_per_second=5.0, concurrency=5, bucket="platform"),
    licence=Licence(name="Anymail Finder Terms", url="https://anymailfinder.com/terms", resale="unconfirmed"),
    data_scope="shared",
)


class AnymailFinder:
    name = "anymailfinder"
    spec = SPEC

    def __init__(self, api_key: str): ...

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]: ...
```

What to know:

- **Confidence.** Keep an address only when the provider's confidence is at least 0.7: call
  `confident()` from `prospektor/pipeline/finding.py` on the provider's score.
- **Named people.** A finder whose answers name people sets `personal = True` on the class. It is
  asked only for a search that keeps personal addresses, the MCP server never asks it, and its
  answers never enter the shared cache.
- **Errors.** Raise `SourceRejected` (`prospektor/sources/errors.py`) when the key is refused or out
  of credit, and `SourceError(message, retry=True)` for a 429 or a 5xx.

Register it by adding the class to `PROVIDERS` in `prospektor/sources/finders.py`. The constructor
takes the key as its only required argument. The same tuple builds the worker's chain
(`prospektor/workers/finders.py`) and the CLI's and MCP server's chain, so there is nothing else to
register. `PROSPEKTOR_EMAIL_FINDERS` then picks it up in `auto` mode, or by name.

A finder that is not `personal` has its answers cached per domain in `email_finder_cache`, whose
`provider` column is checked against a fixed list. Add the name to `FINDERS` in
`prospektor/storage/caches.py` and write a migration that widens the check, the way
`0015_caches_take_new_providers.py` does (see [migrations](./development.md#migrations)).

Test it against a mocked transport, as `tests/test_finder_providers.py` does:

```python
def test_it_reads_the_documented_answer():
    def vendor(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "test-key"
        return httpx.Response(200, json={"email_status": "valid", "valid_emails": ["info@dental.example"]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(vendor)) as http:
            ctx = CallContext(org_id="org_1", search_id="srch_1", budget=Budget("anymailfinder"),
                              deadline=datetime.now(UTC) + timedelta(minutes=3), http=http)
            return await AnymailFinder("test-key").find("dental.example", ctx)

    [found] = asyncio.run(go())
    assert (found.value, found.source) == ("info@dental.example", "anymailfinder")
```

Use a domain such as `dental.example` in tests: addresses at `example.com` are dropped as
placeholders. Also test a refused key (`SourceRejected`), a 429 (`SourceError` with `retry=True`),
and an answer with nothing in it. More about the finder chain: [email finders](../providers/email-finders.md) and
[the waterfall](../providers/waterfall.md).

## An email verifier

A verifier answers one question about one address.

```python
STATUSES = ("ok", "catch_all", "invalid", "disposable", "unknown")


class Verifier(Protocol):
    name: str

    async def verify(self, email: str) -> str:
        """One of STATUSES. Raises VerifierError when the provider gave no answer."""
        ...

    async def aclose(self) -> None: ...
```

Map the vendor's answers onto `STATUSES`. Only `ok` vouches for an address. The chain asks the next
verifier after `catch_all`, `unknown` or an error, so map anything the vendor is unsure about to
`unknown`.

The chain also reads three class attributes and builds the verifier from its key.
`prospektor/verify/zerobounce.py` is a complete example:

```python
class ZeroBounce:
    name = "zerobounce"
    key_env = "PROSPEKTOR_ZEROBOUNCE_API_KEY"
    usd_per_1000 = Decimal("6.49")

    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None): ...

    async def verify(self, email: str) -> str: ...

    async def aclose(self) -> None: ...
```

- Raise `VerifierRejected` when the account cannot verify anything (a bad key, no credits). The
  chain then skips that verifier for the rest of its life.
- Raise `VerifierError(message, retry=True)` for timeouts, 5xx answers and rate limits.

Register it by adding the class to `PROVIDERS` in `prospektor/verify/chain.py`.
`PROSPEKTOR_EMAIL_VERIFIERS` then picks it up in `auto` mode, or by name, and the error shown when no
verifier key is set lists it on its own. The `--verify` help text in `prospektor/cli.py` names the
verifier keys by hand; add yours there.

Verdicts are cached in `verification_cache`, whose `provider` column is checked against a fixed
list. Add the name to `VERIFIERS` in `prospektor/pipeline/events.py` and widen the check in a
migration, as `0015_caches_take_new_providers.py` does.

Test it with a client on a mocked transport, as `tests/test_verifier_chain.py` does:

```python
def test_it_sends_the_key_and_reads_valid_as_ok():
    sent: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"status": "valid", "sub_status": ""})

    verifier = ZeroBounce("test-key", httpx.AsyncClient(transport=httpx.MockTransport(vendor)))
    assert asyncio.run(verifier.verify("info@example.com")) == "ok"
    assert sent[0].url.params["api_key"] == "test-key"
```

Also test that every vendor status maps onto one of `STATUSES`, and that a refused key raises
`VerifierRejected`. More: [verifiers](../providers/verifiers.md).

## A discovery or enrichment source

A live connector is called while a search runs. It declares what it is in a `SourceSpec` and
implements the methods its capabilities name:

```python
class LiveConnector(Protocol):
    spec: SourceSpec

    async def check(self, credential: str) -> None: ...
    def estimate(self, query: PlaceQuery) -> CostEstimate: ...
    def search(
        self, query: PlaceQuery, ctx: CallContext, resume_token: str | None = None
    ) -> AsyncIterator[DiscoveryPage]: ...
    async def enrich(self, lead: Any, ctx: CallContext) -> Any: ...
    async def aclose(self) -> None: ...
```

| Capability | Methods it needs |
| --- | --- |
| `Capability.DISCOVER` | `search()` and `estimate()` |
| `Capability.ENRICH_PLACE` | `enrich()` (a `LeadView` in, an `Enrichment` or `None` out) |
| An org-scoped credential | `check()` as well |

The registry refuses a connector whose spec contradicts itself or that lacks a method its
capabilities name (`spec_problems()` in `prospektor/sources/spec.py`). The connectors in the code
take the HTTP client as an optional second argument to `check()`, and the API passes one in:

```python
async def check(self, credential: str, http: httpx.AsyncClient | None = None) -> None: ...
```

`search()` yields one `DiscoveryPage` per paid request or tile, each with its normalised
`PlaceRecord`s and a `resume_token`. The worker stores the token after each page, so a search that is
interrupted continues after the last stored page. The last page has `resume_token=None`.
`prospektor/sources/live/google_places.py` is the reference implementation.

The spec:

```python
class SourceSpec(BaseModel, frozen=True):
    name: str
    kind: Literal["bulk", "live"]
    capabilities: frozenset[Capability]
    provides: frozenset[Provides] = frozenset()
    countries: frozenset[str] | None = None      # None = worldwide
    credential: CredentialSpec = CredentialSpec()
    cost: CostModel = CostModel()
    rate_limit: RateLimit | None = None          # None for bulk
    timeout_s: float = 30.0
    licence: Licence
    data_scope: Literal["shared", "org"]
    default_enabled: bool = False
    acknowledgement: str | None = None
    verified: bool = True    # False: built to the documented format, never run against the real source
```

### Credential scope

`CredentialSpec.scope` decides whose key a source runs on, and that decides where its data may go:

| Scope | Key | Data scope | Notes |
| --- | --- | --- | --- |
| `none` | None | `shared` | Open data. |
| `platform` | The deployment's, from `env_var` (must start with `PROSPEKTOR_`) | `shared` | Results may be shared between organisations. |
| `org` | The organisation's own, stored encrypted with `PUT /api/v2/sources/{name}/credentials` | `org` | Results stay with that organisation. Never on by default. Set `provider`; `env_var` is an optional deployment-wide fallback. |

An org-scoped source's name also goes in `ORG_SCOPED_SOURCES` in `prospektor/sources/spec.py`.

### Licence and acknowledgement

`Licence` records the terms: `name`, `url`, the `attribution` text that must be shown (or `None`),
and `resale`: `allowed`, `org_only`, `customer_risk` or `unconfirmed`. A source whose terms neither
allow nor forbid sharing its data ships switched off: add its name to `DISABLED_BY_DEFAULT` in
`prospektor/sources/registry.py`. Operators turn sources off with `PROSPEKTOR_SOURCES_DISABLED`.

When an organisation owner must accept a statement before the source runs, write the statement as an
`Acknowledgement` in `prospektor/sources/acknowledgements.py`, add it to `_BY_VERSION`, and set
`spec.acknowledgement` to its version. The owner accepts it with
`POST /api/v2/sources/{name}/acknowledge`; until then the source cannot be enabled. A changed text is
a new version, which every organisation must accept again. Google Places is the example.

### Register it

1. Add the name to `SOURCE_NAMES` in `prospektor/sources/spec.py`. Source names are stored values.
2. Register an instance in `catalogue()` in `prospektor/sources/registry.py`.
3. Write a migration that adds the name to the `source` check of `org_sources`. For an org-scoped
   source, also add it to the customer-source list behind the `key_scope` checks of `lead_contacts`
   and `lead_sources` (both first written in migrations `0001` and `0002`).

Test it with a fake vendor behind `httpx.MockTransport`, the way `tests/google_fakes.py` stands in for
Google's Text Search, and assert that the spec is sound:

```python
def test_the_spec_is_sound():
    assert spec_problems(MySource.spec) == []
    assert "my_source" in catalogue().names()
```

Then test `search()` page by page, a resume from a stored token, a refused key in `check()`
(`SourceRejected`), and a budget that runs out. More: [discovery sources](../providers/discovery-sources.md).

## A push target

A push target sends leads to a customer's own tool. It talks to its vendor and nothing else: no
database, no Redis. The framework hands it an authenticated client and takes back one result per
record.

```python
class Provider(Protocol):
    name: str
    auth: AuthSpec
    capabilities: frozenset[Capability]
    limits: tuple[RateLimit, ...]
    objects: tuple[ObjectSpec, ...]  # in push order

    def authorize_url(self, state: str, redirect_uri: str) -> str: ...
    def client(self, creds: Credentials) -> httpx.AsyncClient: ...
    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials: ...
    async def validate(self, creds: Credentials) -> AccountInfo: ...
    async def refresh(self, creds: Credentials) -> Credentials: ...
    async def revoke(self, creds: Credentials) -> None: ...

    def default_mapping(self) -> list[MappingRule]: ...
    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]: ...
    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None: ...

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]: ...
    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]: ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]: ...
    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]: ...
```

Implement what your `auth.kind` and `capabilities` need, and raise `NotImplementedError` from the
rest:

| Part | Needed when |
| --- | --- |
| `authorize_url`, `exchange_code`, `refresh` | `AuthSpec(kind="oauth2")` |
| `client`, `validate`, `revoke` | Always |
| `default_mapping`, `describe_fields`, `prepare` | Always: the field mapping the customer edits |
| `push` | `Capability.PUSH` |
| `link` | The target links contacts to companies after creating them |
| `verify_webhook` | `Capability.INBOUND_WEBHOOK` (unsubscribes, deletions, merges sent by the vendor) |
| `pull_events` | `Capability.PULL` (a daily poll for the same events) |

`push()` returns one `ItemResult` per record, in order: `created`, `updated`, `unchanged`, `failed`
or `unknown` (sent, with no answer). A failure of the whole call raises `ProviderError` with one of
the shared error codes (`auth_expired`, `rate_limited`, `quota_exhausted`, `invalid_value`,
`network` and others listed in `ErrorCode`), so the dashboard can explain it without knowing the
vendor.

Optional attributes the framework reads when present:

- `default_settings`: the connection's starting settings.
- `send_test(creds)`: posts a sample record when the customer tests the connection.
- `resendable(kind, out)`: whether a delivery may be sent again.
- `submissions_left(settings)`: for a target that caps how many records it takes.
- `key_auth`: a pasted-key `AuthSpec` beside OAuth.

Two small examples to copy from:

- `prospektor/integrations/providers/webhook.py`: a signed JSON POST per lead to a pasted URL.
  `AuthSpec(kind="webhook_url")`, `Capability.PUSH` only, about 280 lines.
- `prospektor/integrations/providers/clay.py`: one row per lead to a Clay table's webhook, with a
  submission cap and `unknown` results for posts that got no answer.

`prospektor/integrations/providers/hubspot.py` shows OAuth, upserts, linking, inbound webhooks and
the daily poll.

Register it in `providers()` in `prospektor/integrations/registry.py`. A target that needs an OAuth
app of yours is offered only when its client ID and secret are set (`PROSPEKTOR_<NAME>_CLIENT_ID`,
`PROSPEKTOR_<NAME>_CLIENT_SECRET`); one that needs no app is always offered.
`PROSPEKTOR_SOURCES_DISABLED` removes either. Add its display name to `_LABELS` in
`prospektor/interfaces/api_v2/routers/integrations.py`.

Every provider's constructor accepts a transport, so the test injects `httpx.MockTransport`. From
`tests/test_integration_webhook.py`:

```python
async def test_a_post_carries_the_schema_and_an_idempotency_key():
    seen: list[httpx.Request] = []

    def receiver(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "success"})

    async def resolve(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]  # a public address, so the SSRF guard lets it through

    async def no_wait(seconds: float) -> None:
        pass

    provider = Webhook(transport=httpx.MockTransport(receiver), resolve=resolve, sleep=no_wait)
    creds = Credentials(webhook_url="https://hooks.example.com/catch/1")
    ctx = Ctx(http=provider.client(creds), settings=dict(provider.default_settings))

    [result] = await provider.push(ctx, "row", [OutRecord(record_key="pk-1", payload={"id": "pk-1"})])

    assert result.status == "created"
    assert json.loads(seen[0].content)["schema"] == "prospektor.lead.v1"
```

Also test that the registry offers it and that `PROSPEKTOR_SOURCES_DISABLED` removes it, that each
refusal maps to the right `ProviderError` code, and that retries stop where they should. More:
[integrations](../integrations/index.md) and [webhooks](../integrations/webhooks.md).
