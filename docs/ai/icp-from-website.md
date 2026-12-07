---
title: ICP from your website
description: How Prospektor reads your own website to describe who you sell to, and how to use the result in a search from the API, the CLI or the MCP server.
---

Writing a good ideal-customer description is the hardest part of scoring. Prospektor can draft one
for you: give it your own website and it reads a few pages, then returns what you sell, the offer a
first email could lead with, the kinds of local business that buy it, where you work, your tone, and
who is not a fit. It also returns a ready `icp` text you can pass straight to a search.

## What it reads

1. Your home page, after checking robots.txt. If robots.txt disallows it, or the page does not load,
   the job fails (see [errors](#job-status-and-errors)).
2. Up to seven more pages on the same site whose address or link text suggests who the product is
   for: about, pricing, plans, product, features, services, solutions, customers, case studies,
   industries, sectors, clients, testimonials, how it works. Files (PDFs, images, archives, video)
   and login, cart, checkout and account pages are skipped. Each page is checked against robots.txt
   first.

At most 8,000 characters are kept per page and 60,000 in all. Pages are fetched with the same
fetcher the crawl uses, so the SSRF guard applies: an address that resolves to a private or local
network is refused. The page text is passed to the model as untrusted data.

## What comes back

| Field | Meaning |
|---|---|
| `product` | One plain sentence on what you sell. |
| `offer` | One or two sentences a first email could use: the concrete benefit to the buyer. |
| `target_categories` | Kinds of local business that buy it, in business-directory words, most likely first. Up to 12. |
| `target_regions` | Places the site says you serve. Empty when it does not say. |
| `tone` | Three or four words for how the site writes. |
| `disqualifiers` | Kinds of business that would not buy, competitors included. |
| `icp` | The profile as the plain-words ideal customer a search takes. |
| `pages_read` | How many pages were read. |
| `generated_by` | `model`, or `heuristic` when no model answered. |

The model is told to use only what the pages say and to leave a field empty rather than guess. It
looks for evidence of who actually buys (case studies, testimonials, customer logos, pricing tiers)
rather than the home page's pitch.

The `icp` text looks like this:

```text
Local businesses of these kinds: dentist, orthodontist, dental clinic.
They would buy: Text-message appointment reminders and recall campaigns for dental practices.
Where: Leeds, UK; Manchester, UK.
Not a fit: dental laboratories; corporate dental chains.
```

Edit it before you use it: it is a starting point, and you know your customers better than your
home page does.

### Without a model

With no model configured, or when the model's answer cannot be used, the profile is built from your
home page's `<title>` and meta description (or `og:description`): `product` and `offer` are the
description, the lists are empty, and `tone` is `friendly and professional`. `generated_by` is
`heuristic`. On a hosted deployment, a refused model key or a provider outage also gives this
profile rather than a failed job.

## API

Reading a site takes a few seconds to a minute, so the API runs it as a job on `worker-enrich`
(task `ai.icp_from_site` on the `enrich` queue). It costs no credits; the model's tokens are counted on
the usage counters with source `icp_from_site:{provider}/{model}`.

### Start a job

`POST /api/v2/ai/icp-from-site` needs a session or an API key with the `write` scope, uses the `ai`
rate class, and honours an `Idempotency-Key` header.

| Field | Type | Rule |
|---|---|---|
| `url` | string | 4 to 2,048 characters. The http(s) address of your own website; `example.com` is read as `http://example.com`. |

| Status | Meaning |
|---|---|
| `202` | The job is queued. The body is an `IcpJob` and `Location` points at it: `/api/v2/ai/icp-from-site/{id}`. |
| `422 validation_failed` | Not an http(s) address with a public domain name (for example an IP address, `localhost` or `ftp://`). |
| `503 unavailable` | Redis, where jobs are kept, is not reachable. Try again shortly. |

### Poll it

`GET /api/v2/ai/icp-from-site/{id}` needs the `read` scope and returns the `IcpJob`. Poll every one to
two seconds until `status` is `done` or `failed`. Jobs are kept in Redis for 24 hours and are not
stored in Postgres. An unknown id, an expired job or another organisation's job is `404 not_found`.

### Job status and errors

| Field | Values |
|---|---|
| `id` | `icp_` followed by a ULID. |
| `status` | `queued`, `running`, `done`, `failed`. |
| `url` | The address as it will be read. |
| `created_at`, `finished_at` | Timestamps; `finished_at` is null until the job ends. |
| `profile` | The fields above (`product` to `disqualifiers`), once `done`. |
| `icp`, `pages_read`, `generated_by` | Once `done`. |
| `error` | Once `failed`: `robots` (robots.txt disallows the home page), `blocked` (the site refused the crawler) or `error` (the home page did not load). |

A job that stays `queued` for more than a minute usually means no `worker-enrich` is consuming the
`enrich` queue.

### Example

```sh
HOST=https://leads.example.com
AUTH="Authorization: Bearer $PROSPEKTOR_API_KEY"

JOB=$(curl -s -X POST "$HOST/api/v2/ai/icp-from-site" \
  -H "$AUTH" -H "Content-Type: application/json" \
  -H "Idempotency-Key: icp-$(date +%s)" \
  -d '{"url": "example.com"}' | jq -r .id)

while :; do
  BODY=$(curl -s "$HOST/api/v2/ai/icp-from-site/$JOB" -H "$AUTH")
  STATUS=$(echo "$BODY" | jq -r .status)
  [ "$STATUS" = done ] || [ "$STATUS" = failed ] && break
  sleep 2
done

echo "$BODY" | jq '{status, error, generated_by, icp, offer: .profile.offer}'
```

Pass the result into a search as `icp`, `offer` and `tone` (see [scoring](./scoring.md#turning-it-on)).

## CLI

`--icp-from URL` reads your site before the search and fills `--icp`, `--offer` and `--tone`. A value
you pass yourself wins over what the site says.

```sh
prospektor search dentist --region "Leeds, UK" --icp-from example.com --draft --sender-name "Sam"
```

The CLI prints what it read before the search starts:

```text
Read 5 pages of http://example.com, by the model
  sells: Text-message appointment reminders and recall campaigns for dental practices.
  to: dentist, orthodontist, dental clinic
```

Without a model the second part reads `from its title and description (no AI provider)`. If the site
cannot be read, or the provider refuses the key or is down, the CLI stops with
`Could not read <url>: ...` and exit code 1.

## MCP

`build_icp(url)` reads the site and returns `product`, `offer`, `target_categories`, `target_regions`,
`tone`, `disqualifiers`, `icp`, `pages_read`, `generated_by` and `usage` (tokens and `est_cost_usd`).
Pass `icp` and `offer` on to `search_leads`. A bad address, an unreadable site or a provider failure
comes back as a tool error that says which.
