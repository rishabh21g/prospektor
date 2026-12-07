---
title: API overview
description: How the HTTP API works. Base URL, authentication, tenancy, idempotency, rate limits, errors, credits, pagination, event streams and the OpenAPI document.
---

Everything the web app does goes through one HTTP API under `/api/v2`. Your own code, Clay, Zapier
and the dashboard all call the same endpoints. This page covers the rules every endpoint shares. For
a walk-through from API key to CSV, read [First search with the API](../getting-started/first-search.md).
For every endpoint and field, use the [reference](#reference).

## Base URL

The API is served on the same host as the web app, under `/api/v2`:

```text
https://leads.example.com/api/v2
```

A reverse proxy sends `/api` to the `api` service and everything else to the web app (see
[Docker Compose](../self-hosting/docker-compose.md)). Bodies are JSON in UTF-8 with
`Content-Type: application/json`. Unknown request fields are refused with `422 validation_failed`;
ignore response fields you do not know. IDs are opaque strings made of a short prefix and a ULID
(`srch_01J…`, `lead_01J…`). Times are RFC 3339 in UTC.

## Authentication

There are two ways to call the API.

| Caller | Credential | Header |
| --- | --- | --- |
| Programs | API key, `pk_live_` followed by 43 characters | `Authorization: Bearer pk_live_…` or `X-API-Key: pk_live_…` |
| The web app | Session cookie `__Host-pk_session` | the cookie, plus `X-CSRF-Token` on every write |

When a request carries both a key and a cookie, the key is used. A key that is not valid (unknown,
revoked or expired) gets `401 unauthenticated` with `WWW-Authenticate: Bearer`.

### API keys and scopes

Create keys in the web app under **Settings → API keys**, or with `POST /api/v2/api-keys` from a
signed-in session. Creating a key needs the `admin` role. The secret is shown once; only its hash is
stored. A key belongs to one organisation and carries one or more scopes:

| Scope | Dashboard label | Allows |
| --- | --- | --- |
| `read` | Read | Every `GET`: searches, leads, lists, credits, usage, estimates. |
| `write` | Write | Changes: submit and cancel searches, lists, exports, drafts, pushes. |
| `enrich` | Lookups | `GET` and `POST /enrich/company` only. A key with just this scope is the one to give Clay. |

New keys get `read` and `write` unless you choose otherwise. A key without the scope an endpoint
needs gets `403 insufficient_scope` (`details.required` names the scope). Endpoints that manage
people, sessions and keys accept only a signed-in user; a key gets `403 session_required`.

### Sessions

The web app signs in with `POST /api/v2/auth/login`, which sets `__Host-pk_session` (HttpOnly,
Secure, this host only) and `pk_csrf`. Every `POST`, `PUT`, `PATCH` and `DELETE` sent with the cookie
must carry `X-CSRF-Token` with the value of `pk_csrf` (also returned as `csrf_token` by
`GET /api/v2/auth/session`), an `Origin` equal to `PROSPEKTOR_PUBLIC_ORIGIN`, and a JSON content type.
Otherwise the answer is `403 csrf_failed`. Key requests skip these checks.

A session user acts in roles: `member`, `admin` and `owner`. Changing members, roles and keys needs
`admin` or `owner`; deleting the organisation needs `owner`.

## Tenancy

Every request acts on one organisation: the key's, or the session's active organisation
(`POST /auth/switch-org` changes it). A record that belongs to another organisation answers
`404 not_found`, exactly as if it did not exist.

## Idempotency keys

Endpoints that create something or spend credits honour an `Idempotency-Key` header:

| Endpoint | Endpoint |
| --- | --- |
| `POST /searches` | `POST /leads/bulk` |
| `POST /exports` | `POST /lists` |
| `POST /api-keys` | `POST /orgs` |
| `POST /org/invitations` | `POST /connections` |
| `POST /connections/{id}/pushes` | `POST /sync-runs/{id}/retry` |
| `POST /sources/{name}/purge` | `POST /ai/icp-from-site` |
| `POST /leads/{lead_id}/draft` | |

On any other route the header is ignored. The rules:

- The key is 1 to 128 printable ASCII characters, no spaces. Anything else is
  `422 validation_failed` with `fields["Idempotency-Key"]`.
- It is scoped to your organisation and the route, and kept for 24 hours.
- Same key, same body: the stored status and body come back with `Idempotent-Replayed: true`, and
  nothing runs again. Headers are not stored, so a replayed `202` has no `Location`; the id is in the body.
- Same key, different body: `422 idempotency_key_reuse`. Bodies are compared as JSON, so key order
  and spacing do not matter.
- Same key while the first request is still running: `409 idempotency_in_progress`. A first request
  that has not finished after 5 minutes is treated as abandoned and the key can be used again.
- A `5xx` answer is not stored, so retrying with the same key runs the request again.

Use a fresh UUID per logical operation and reuse it on every retry of that operation.

## Rate limits

Each route belongs to a limit class. A request is counted against your key (or user) and against
your organisation; anonymous requests are counted by IP address. The defaults, as
`requests per minute / burst`:

| Class | Routes | Per key | Per user | Per org | Per IP |
| --- | --- | --- | --- | --- | --- |
| `read` | every `GET` without its own class | 300/100 | 600/200 | 1500/500 | |
| `write` | every other method without its own class | 60/30 | 120/60 | 300/100 | |
| `suggest` | category and region suggestions | 300/100 | 300/100 | 1500/500 | |
| `estimate` | `POST /searches/estimate` | 30/10 | 30/10 | 60/20 | |
| `search_submit` | `POST /searches` | 10/5 | 10/5 | 20/10 | |
| `bulk` | bulk lead, list and suppression changes | 20/10 | 20/10 | 60/20 | |
| `export` | CSV exports, file exports, pushes | 6/3 | 6/3 | 12/6 | |
| `enrich` | `/enrich/company` | 600/100 | 60/20 | 1200/200 | |
| `ai` | `/ai/icp-from-site`, `/leads/{id}/draft` | 30/10 | 30/10 | 120/40 | |
| `share` | public share-link page | 60/30 | 60/30 | | 60/30 |
| `auth` | sign-up, sign-in, password reset | | | | 60/30 |
| `public` | public removal requests | | | | 5 per hour |
| `webhook` | inbound webhooks | | | | 600/200 |
| `unauthenticated` | requests with a bad or missing credential | | | | 60/30 |

`/health`, `/ready` and `/meta` are not limited. Override any value with
`PROSPEKTOR_RL_<CLASS>_<SCOPE>` (for example `PROSPEKTOR_RL_SEARCH_SUBMIT_ORG=40/20`);
`PROSPEKTOR_RL_ENABLED=false` turns limiting off. `GET /api/v2/limits` returns the classes in force.

Limited responses carry, for the tightest bucket that applied:

| Header | Meaning |
| --- | --- |
| `X-RateLimit-Limit` | requests per minute |
| `X-RateLimit-Remaining` | requests left in the bucket now |
| `X-RateLimit-Reset` | seconds until the bucket is full again |

Over the limit, the answer is `429 rate_limited` with `Retry-After` in seconds and
`details: {class, scope, retry_after}`. Search quotas are separate: by default an organisation runs 3
searches at a time (more wait as `queued`), holds at most 20 queued, and submits at most 500 a day
(`PROSPEKTOR_MAX_RUNNING_SEARCHES`, `PROSPEKTOR_MAX_QUEUED_SEARCHES`, `PROSPEKTOR_SEARCHES_PER_DAY`).
Past a quota the answer is `429 quota_exceeded`.

## Errors

Every non-2xx answer has the same body:

```json
{
  "error": {
    "code": "insufficient_credits",
    "message": "Not enough credits: a drafted email costs 1 and the balance is 0.",
    "fields": {"budget": "must be at least 2"},
    "details": {"balance": 0, "needed": 1},
    "request_id": "req_01JABCDEF..."
  }
}
```

| Field | Meaning |
| --- | --- |
| `code` | Stable, for programs. Branch on this. |
| `message` | A sentence you can show a person. |
| `fields` | On validation errors: field path to problem, e.g. `"sources.0.name"`. |
| `details` | Extra data for some codes, listed below. |
| `request_id` | Also in the `X-Request-Id` response header. Quote it when reporting a problem. |

You may send your own `X-Request-Id` (8 to 64 characters of `A-Z a-z 0-9 _ . -`); otherwise the API
makes one. The codes by status:

| Status | Codes |
| --- | --- |
| 400 | `bad_request` (body is not valid JSON) |
| 401 | `unauthenticated`, `invalid_credentials` (sign-in) |
| 402 | `insufficient_credits` (`details.balance`, `details.needed`) |
| 403 | `forbidden` (role too low, `details.required`), `insufficient_scope` (`details.required`), `session_required`, `csrf_failed` (`details.reason`), `no_active_org`, `owner_required`, `email_not_verified`, `source_not_acknowledged`, `invitation_email_mismatch`, `signup_closed` |
| 404 | `not_found` |
| 405 | `method_not_allowed` |
| 409 | `conflict`, `email_taken`, `org_already_claimed`, `last_owner`, `search_not_ready` (`details.status`), `search_not_cancellable`, `export_not_ready`, `source_unavailable`, `idempotency_in_progress` |
| 410 | `gone` (expired export or token) |
| 413 | `payload_too_large` (`details.max_bytes`) |
| 422 | `validation_failed` (`fields`), `weak_password`, `invalid_token`, `budget_too_small`, `unknown_category` (`details.suggestions`), `region_not_found`, `selection_too_large`, `export_too_large` (`details.limit`), `idempotency_key_reuse` |
| 429 | `rate_limited`, `quota_exceeded`, `account_locked` (all with `Retry-After` where a wait is known) |
| 500 | `internal` |
| 503 | `unavailable` (database unreachable, or no answer within the request timeout; `Retry-After`), `feature_unavailable` (`details.feature`: this deployment does not run `scoring`, `verification`, `email_finding` or `browser_crawl`), `busy` |

A JSON body is limited to 1 MB (`PROSPEKTOR_JSON_BODY_MAX_BYTES`) and a request to 30 seconds
(`PROSPEKTOR_REQUEST_TIMEOUT_SECONDS`); event streams and CSV downloads are exempt from the timeout.
`GET /api/v2/meta` says which optional features this deployment runs, so a client can hide options
that would answer `503 feature_unavailable`.

## Credits

Searches, drafts and lookups spend the organisation's credits. `GET /api/v2/credits` returns the
balance, the credits held by open searches, and the cost of each unit; `GET /api/v2/me` returns the
same costs with the caller's identity.

| Unit | Default cost | Variable |
| --- | --- | --- |
| Lead | 1 | `PROSPEKTOR_CREDITS_PER_LEAD` |
| Scored lead | 1 | `PROSPEKTOR_CREDITS_PER_SCORED_LEAD` |
| Verified email | 1 | `PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL` |
| Found email | 1 | `PROSPEKTOR_CREDITS_PER_FOUND_EMAIL` |
| Single-business lookup | 1 | `PROSPEKTOR_CREDITS_PER_ENRICH` |
| Model-written email draft | 1 | `PROSPEKTOR_CREDITS_PER_DRAFT` |

Self-hosters can set any cost to `0`. How a search is charged:

1. **Submit.** `POST /searches` reserves credits: the per-lead cost of the options you chose times
   `limit`, capped by `budget` if you send one. With neither, it holds the whole balance. A balance
   below one lead's cost is `402 insufficient_credits`; a `budget` below one lead's cost is
   `422 budget_too_small`. The search stops at the number of leads the reservation pays for.
2. **Discovery.** Once the number of businesses is known, the reservation shrinks to what they can cost.
3. **End.** The search is charged for what it stored (leads, model scores, verified and found
   addresses) and the rest is released. The charge never exceeds the reservation.

`POST /searches/estimate` shows the per-lead cost, the most the search can cost and how many leads
your balance pays for, without spending anything. `GET /credits/ledger` lists every movement and
`GET /usage` the daily counters.

## Pagination

List endpoints use opaque cursors:

```text
GET /api/v2/searches/srch_01J.../leads?limit=100
→ {"data": [ ... ], "next_cursor": "eyJr...", "total": null}
GET /api/v2/searches/srch_01J.../leads?limit=100&cursor=eyJr...
```

- `limit` is 1 to 200, default 50. A few lists set their own range: `GET /searches` takes 1 to 100,
  default 20, and `GET /credits/ledger` 1 to 500, default 50.
- Pass `next_cursor` back as `cursor` until it is `null`. A cursor is signed and bound to the filters
  and sort it came from; sent with different ones, it is `422 validation_failed`.
- `include_total=true` adds `total` on `GET /searches`, `GET /leads`, `GET /searches/{id}/leads`,
  `GET /suppression` and `GET /sync-runs`. Other lists ignore it.
- A lead page can hold fewer rows than `limit`: leads on your suppression list are removed after the
  page is read. Keep following `next_cursor`.

## Event streams

`GET /api/v2/searches/{search_id}/events` streams a search's progress as Server-Sent Events
(`text/event-stream`). It replays the stored events first, then follows the search live.

| Event | `id` | Data |
| --- | --- | --- |
| `status` | the event's sequence number | `{seq, type, stage, at, data, message}`; `type` is one of `search.started`, `plan.region`, `plan.categories`, `plan.sources`, `discover.completed`, `rules.applied`, `stage.started`, `stage.progress`, `stage.completed`, `source.skipped`, `search.warning`, `search.cancelling`, `search.finished` |
| `progress` | none | the search's `progress` object plus `credits: {reserved, claimed}` |
| `end` | none | the final search object; the stream then closes |
| `error` | none | `{"code": "unauthenticated"}`: the key or session was revoked, or the search left your organisation |

A comment line `: keep-alive` is sent after 15 seconds of silence. A stream closes after 30 minutes,
or when the client reads too slowly, with `retry: 1000`; reconnect with `Last-Event-ID` set to the
last `id` you received (or `?after=<seq>`) and you get only what you missed. Treat an unknown `type`
as informational.

Open streams are limited to 5 per user, 10 per key and 30 per organisation, and
`PROSPEKTOR_SSE_MAX_STREAMS` (500) per `api` process. Past that the answer is `429 rate_limited`:
poll `GET /searches/{id}` instead.

## Versioning

The version is in the path. Within `/api/v2`, changes are additive: new endpoints, new optional
request fields, new response fields and new enum values. Write clients that ignore unknown fields and
treat unknown enum values as "other".

## Endpoint families

| Family | Prefix | What it does |
| --- | --- | --- |
| Auth | `/auth` | Sign-up, sign-in, sessions, password reset, email verification. Session only. |
| Account | `/me`, `/account` | Who is calling, with balance and costs; change or delete your account. |
| Organisation | `/org`, `/orgs`, `/invitations` | Settings, members, roles, invitations, audit log. |
| API keys | `/api-keys` | Create, relabel and revoke keys. Session with `admin`. |
| Searches | `/searches` | Estimate, submit, follow, cancel and delete searches; their leads and CSV export. |
| Leads | `/leads` | Leads across searches with filters; one lead with every value's source; bulk actions. |
| Lists | `/lists` | Named lists of leads. |
| Exports | `/exports` | Export files for selections too large to stream. |
| Categories and regions | `/categories`, `/regions/resolve` | Category search and tree; place-name suggestions. |
| Sources | `/sources` | Data sources per organisation, including your own provider keys. |
| Integrations | `/integrations`, `/connections`, `/sync-runs`, `/webhooks` | Push leads to your tools ([integrations](../integrations/index.md)). |
| Enrich | `/enrich/company` | One business by domain or website: emails, phones, sources. |
| AI | `/ai/icp-from-site`, `/leads/{id}/draft` | Ideal customer from your website; grounded email drafts ([AI features](../ai/index.md)). |
| Suppression | `/suppression`, `/public/removal-requests` | Addresses and domains never to return; public removal requests. |
| Share links | `/share-links`, `/public/share-links/read` | Read-only links to a search's results. |
| Credits and usage | `/credits`, `/usage`, `/limits` | Balance, ledger, daily counters, rate limits in force. |
| System | `/health`, `/ready`, `/meta` | Liveness, readiness, and what this deployment can do. |
| Admin | `/admin` | Platform administration, for the addresses in `PROSPEKTOR_PLATFORM_ADMINS`. |

## Reference

- The API reference on the docs site, generated from the OpenAPI document, has one page per group
  with every endpoint's parameters, bodies, responses and error codes: [searches](/docs/api/reference/searches), [leads](/docs/api/reference/leads), [exports](/docs/api/reference/exports), [lists](/docs/api/reference/lists), [categories](/docs/api/reference/categories), [sources](/docs/api/reference/sources), [enrich](/docs/api/reference/enrich), [ai](/docs/api/reference/ai), [integrations](/docs/api/reference/integrations), [suppression](/docs/api/reference/suppression), [share-links](/docs/api/reference/share-links), [credits](/docs/api/reference/credits), [auth](/docs/api/reference/auth), [account](/docs/api/reference/account), [org](/docs/api/reference/org), [api-keys](/docs/api/reference/api-keys), [admin](/docs/api/reference/admin), [system](/docs/api/reference/system).
- [openapi.json](https://github.com/rishabh21g/prospektor/blob/main/docs/api/openapi.json): the OpenAPI document. A running server also serves it at
  `/api/v2/openapi.json`, and interactive docs at `/api/v2/docs` when `PROSPEKTOR_ENV` is not `prod`.

In the document, each operation's `default` response is the error envelope, and an endpoint's own
error codes are listed per status under `x-error-codes`. After changing a route, regenerate the
snapshot from the repository root:

```sh
uv run python -m prospektor.interfaces.api_v2.openapi          # rewrite docs/api/openapi.json
uv run python -m prospektor.interfaces.api_v2.openapi --check  # fail if it is stale
```
