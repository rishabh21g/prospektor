---
title: First search with the API
description: Create an API key, estimate and submit a search, follow its progress, read the leads and download them as CSV, with curl.
---

This page takes you from an API key to a CSV of leads using `curl` and `jq`. It works against any
Prospektor instance: the hosted app or [your own](../self-hosting/index.md). The rules every
endpoint shares (errors, rate limits, pagination, idempotency) are in the
[API overview](../api/overview.md).

## Create an API key

1. Sign in to the web app and open **Settings → API keys**. You need the `admin` or `owner` role.
2. Click to create a key, give it a label and pick its scopes:
   - **Read** (`read`): estimates, searches, leads, credits.
   - **Write** (`write`): submit and cancel searches, exports.
   - **Lookups** (`enrich`): single-business lookups only.
3. Copy the key. It starts with `pk_live_` and is shown once.

For this walk-through the key needs `read` and `write`. Put the host and key in your shell:

```sh
export PK=https://leads.example.com/api/v2
export PK_KEY=pk_live_...
```

Every request sends the key as a bearer token:

```sh
curl -s "$PK/me" -H "Authorization: Bearer $PK_KEY" | jq
```

`GET /me` returns your organisation, its credit balance and what each unit costs. If your client
cannot set `Authorization`, send `X-API-Key: pk_live_...` instead.

## Estimate

`POST /searches/estimate` takes the same body as a search and tells you what it would find and cost.
It spends nothing and creates nothing.

```sh
curl -s "$PK/searches/estimate" \
  -H "Authorization: Bearer $PK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"category": "dentist", "region": "Leeds, UK", "limit": 50}' \
  | jq '{region: .region.name, categories, expected_leads, cost, balance, affordable_leads, warnings}'
```

The body fields you will use most:

| Field | Meaning |
| --- | --- |
| `category` | Business type in plain words (`"dentists"`, `"cafe, coffee shop"`), or several separated by commas. |
| `categories` | Canonical category ids; find them with `GET /categories?q=dent`. Sent with `category`, the search reads both. |
| `region` | A place name (`"Leeds, UK"`) or `"lat,lng"`. Coordinates need `radius_km`. |
| `radius_km` | Search a circle around the region's centre instead of its bounds. |
| `limit` | The most leads to keep. |
| `crawl` | Read each business's own website for emails and phones. Default `true`. |
| `budget` | The most credits the search may spend. |

`expected_leads` is a `{low, high}` range, `cost.unit` the credits per lead for the options you
chose, `cost.max` the most the search can cost, and `affordable_leads` how many leads your balance
pays for. A category the API does not know answers `422 unknown_category` with
`details.suggestions`, from the estimate and from submit alike; a place it cannot find answers
`422 region_not_found`. The words resolve the same way here, in the search itself and in the CLI
([how](../architecture/pipeline.md#plan)).

Options such as `verify`, `find_emails`, `browser` and `icp` (scoring) run only when the instance
has them switched on. `GET /meta` lists them under `features`; asking for one that is off answers
`503 feature_unavailable`.

## Submit

`POST /searches` starts the search. Send an `Idempotency-Key` so a retry after a network error cannot
start it twice or spend credits twice:

```sh
SEARCH=$(curl -s "$PK/searches" \
  -H "Authorization: Bearer $PK_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"category": "dentist", "region": "Leeds, UK", "limit": 50, "name": "Leeds dentists"}' \
  | jq -r .id)
echo "$SEARCH"
```

The answer is `202 Accepted` with a `Location` header and the search object, whose `status` starts
as `queued`. Submitting reserves credits for up to `limit` leads; what the search does not use is
released when it ends ([how credits work](../api/overview.md#credits)). Not enough credits answers
`402 insufficient_credits` with `details.balance` and `details.needed`.

If you retry with the same key and body, you get the first answer back with `Idempotent-Replayed: true`.
Reusing a key with a different body is `422 idempotency_key_reuse`.

## Follow progress

Poll the search every few seconds until `status` is one of `done`, `partial`, `failed` or
`cancelled`:

```sh
while :; do
  STATE=$(curl -s "$PK/searches/$SEARCH" -H "Authorization: Bearer $PK_KEY")
  echo "$STATE" | jq -r '"\(.status)  \(.progress.stage)  \(.progress.message)"'
  case $(echo "$STATE" | jq -r .status) in done|partial|failed|cancelled) break ;; esac
  sleep 3
done
```

`progress` carries counters as they fill in: `discovered`, `leads`, `with_website`, `with_email`,
`with_phone`, `crawl_done` of `crawl_total`, and so on. `partial` means the search finished but a step
could not run for every lead (for example a provider was unavailable); `error_code` says which.

Or stream the events instead of polling:

```sh
curl -sN "$PK/searches/$SEARCH/events" -H "Authorization: Bearer $PK_KEY"
```

The stream sends `status` events (each with an `id`), `progress` snapshots, and a final `end` event
carrying the finished search, then closes. If it drops, reconnect with `Last-Event-ID` set to the last
`id` you saw. Details are in [event streams](../api/overview.md#event-streams).

## Read the leads

Leads are readable as soon as discovery has stored them; before that the endpoint answers
`409 search_not_ready`. Pages are cursor-based:

```sh
curl -s "$PK/searches/$SEARCH/leads?limit=100&has_email=true" -H "Authorization: Bearer $PK_KEY" \
  | jq '{complete, next_cursor, leads: [.data[] | {name, website, phones: [.phones[].value], emails: [.emails[].value]}]}'
```

To fetch every page:

```sh
CURSOR=""
while :; do
  PAGE=$(curl -s "$PK/searches/$SEARCH/leads?limit=200${CURSOR:+&cursor=$CURSOR}" -H "Authorization: Bearer $PK_KEY")
  echo "$PAGE" | jq -c '.data[] | {id, name, website}'
  CURSOR=$(echo "$PAGE" | jq -r '.next_cursor // empty')
  [ -z "$CURSOR" ] && break
done
```

`complete` is `false` while the search can still add or fill in rows. Useful query parameters:
`has_email`, `has_phone`, `has_website`, `email_kind` (`generic` or `personal`), `min_score`,
`crawl_status`, `q`, `category` (ids or plain words, comma-separated; a broad category such as
`health_care` includes the narrower ones), and `sort` (`score`, `confidence`, `name` or
`created_at`, with `-` for descending; the default is `-confidence`, or `-score` when the search was
scored).

Every phone and email in a lead lists where it came from:

```sh
curl -s "$PK/leads/LEAD_ID" -H "Authorization: Bearer $PK_KEY" \
  | jq '.emails[] | {value, kind, source, page, fetched_at, verification}'
```

`source` is `crawl` (with the `page` it was read on), `overture` (the map data), or the name of the
other source or email finder that supplied it. `GET /leads/{lead_id}` also lists the searches, lists and pushes the
lead has been part of.

## Export CSV

Once the search has ended, download its leads as CSV:

```sh
curl -s "$PK/searches/$SEARCH/export.csv" -H "Authorization: Bearer $PK_KEY" -o leads.csv
```

It takes the same filters as the lead list (`?has_email=true`). The download is limited to 10,000
rows (`PROSPEKTOR_EXPORT_SYNC_ROWS` on your own instance); past that the answer is
`422 export_too_large`, and `POST /exports` builds a file in the background instead. Before the search
has ended the answer is `409 search_not_ready`.

## Look up one business

To get the contacts of one site without running a search, use `/enrich/company` with a key that has
the `enrich` scope:

```sh
curl -s "$PK/enrich/company" \
  -H "Authorization: Bearer $PK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"domain": "example.com"}' \
  | jq '{status, best_email, best_phone, emails: [.emails[].value], phones: [.phones[].value]}'
```

A site seen in the last 30 days (`max_age_days`, 1 to 365) answers at once. Otherwise the site is
crawled and the request waits up to 20 seconds; if the crawl is still running, the answer is
`202` with `{"status": "pending", "retry_after": 5}` and a `Retry-After` header, so ask again then.
`status` in a finished answer is `ok`, `blocked` or `not_found`. A lookup costs one credit and a
domain is charged at most once per UTC day, so repeating it is safe. The same lookup is available as
`GET /enrich/company?domain=example.com` for tools that can only send a GET.

## Next

- The [API overview](../api/overview.md) and the [reference](../api/overview.md#reference) for every
  endpoint.
- [AI features](../ai/index.md): score leads against your ideal customer and draft first emails.
- [Integrations](../integrations/index.md): push leads to HubSpot, Apollo, Clay or a webhook.
