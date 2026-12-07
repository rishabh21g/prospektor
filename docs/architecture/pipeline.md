---
title: Pipeline
description: The stages a search runs, from region and category to delivered leads, and how every value keeps a record of where it came from.
---

A search is a small graph of tasks. Search-level stages run once per search; per-lead stages run once
per lead, side by side across the workers. The stage functions live in `prospektor/pipeline/stages/`
and are the same in local mode (CLI and MCP server) and on the server. On the server each stage is a
row in `search_tasks` and a message on a queue (see [queues and workers](./queues-and-workers.md)).

```text
search level      plan --> discover (optional, one task per page) --> resolve
                                                                         |
                                     one chain per lead, created by resolve
                                                                         v
per lead          [website] --> crawl --> merge --> enrich --> score --> [opener]
                                                                         |
search level      finalize  <-- created when the search has no open task left
                     |
                     v
deliver           leads in the API and dashboard, CSV and JSON Lines exports, lists,
                  share links, pushes to your own tools
```

| Stage | Queue | Worker | Runs when |
| --- | --- | --- | --- |
| `plan` | `search` | `worker-search` | Always, first |
| `discover:<source>:<page>` | `search` | `worker-search` | The search names a live discovery source |
| `resolve` | `search` | `worker-search` | Always, after plan or the last discover page |
| `website` | `enrich` | `worker-enrich` | Website search is on and the lead has no website |
| `crawl` | `crawl` | `worker-crawl` | Crawling is on and the lead's site is not in the site cache |
| `merge` | `search` | `worker-search` | The lead has a website to read |
| `enrich` | `enrich` | `worker-enrich` | The lead has emails to check, or email finding or an own-key enricher was asked for |
| `score` | `enrich` | `worker-enrich` | The search has an ICP |
| `opener` | `enrich` | `worker-enrich` | The lead scored at or above the threshold (default 60) |
| `finalize` | `search` | `worker-search` | Always, last |

A lead skips the stages it does not need: a lead without a website goes straight to `enrich` or
`score`, and a lead whose site is already cached goes straight to `merge`. A per-lead task that fails
for good never fails the search; the lead moves on to the next stage with what it has.

## plan

Resolves the region to a centre and a bounding box (Nominatim, cached in `geocode_cache` for 180
days; `lat,lng` with a radius skips the lookup), maps the category text to category codes, and pins
the lake release the search reads, so a retried task sees the same data. An unknown region or
category fails the search with `region_not_found` or `unknown_category`.

The category text is resolved by one resolver (`prospektor/taxonomy/resolve.py`), the same in local
mode, in the worker, in the API's estimate and submit check, and first in `GET /categories`. Each
comma-separated term is tried in this order, and the first step that matches wins:

1. A synonym, a category id or a category label, ignoring case and accents, then with the last word
   and then every word made singular: `Dentists` and `dentistry` are `dental_clinic`, `Cafés` is
   `cafe`, `plumbers` is `plumbing`.
2. The term split on `&`, `and`, `/`, `+` or `;`, each part resolved alone: `restaurants & bars`.
   A label with `and` in it, such as `arts and entertainment`, matched in step 1 already.
3. The term without words such as `contractor`, `company`, `firm`, `clinic` or `services`:
   `roofing contractors` is `roofing`.
4. Every category whose id has a word starting with the term's stem: `cleaning` is every kind of
   cleaning service.

A category includes everything beneath it in the tree: `health_care` reads dentists and doctors too.
Each source is filtered with that expanded set: Overture by its hierarchy, its basic category and
its alternate categories; Foursquare, AllThePlaces and Google Places through their mapping files
(`prospektor/taxonomy/data/mappings/`), where a Foursquare label below a mapped one counts as a kind
of it.

## discover

Live sources, such as Google Places with the organisation's own key, are fetched one page per task.
Each page is stored with the connector's resume token before the next is asked for, so a restart
continues from the last stored page instead of paying for it again. A source that keeps failing is
skipped with a `source.skipped` event; the search goes on without it. The bulk sources need no
discover step: they are already in the places lake. See
[discovery sources](../providers/discovery-sources.md).

## resolve

The heavy step, at most `PROSPEKTOR_SEARCH_HEAVY_CONCURRENCY` (default 2) at once per
`worker-search` process:

1. Read the candidate places inside the bounding box from the lake with DuckDB, above
   `min_confidence` (default 0.6), and add the records the live sources returned.
2. Entity resolution (`prospektor/resolution/`): records are compared on phone, domain, a normalised
   name and a normalised address, and a cluster of records becomes one lead. Each field comes from
   the highest-ranked source that has it, and the lead's identity is its anchor record's
   `place_key`, so the same business keeps its key across searches.
3. Dedupe (`prospektor/core/dedupe.py`): two leads are one when they share a phone and a domain, or
   sit within 250 m and share a phone, a domain or a near-identical name. Branches of a chain in
   different suburbs stay separate.
4. Drop leads and emails on the suppression list, and personal addresses unless the search asked
   for them.
5. Sort by confidence, apply the limit, and store the leads. Lead ids are derived from the search
   and the place key, so a repeated `resolve` inserts nothing twice.
6. Trim the credit reservation to what the stored leads can cost, and create each lead's first task.

## website (optional)

For a lead that has no website, the platform's web-search provider (Serper or Brave) is asked for
one. A result that can be tied to the business is stored as the lead's website and handed to
`crawl`. It is off unless `PROSPEKTOR_WEBSITE_SEARCH` is set and a provider key is present, and at
most `PROSPEKTOR_WEBSITE_SEARCH_MAX_PER_SEARCH` (default 100) leads per search are looked up. The
provider's answer is cached first, so a repeat costs nothing. A lead known only through an
organisation's own key is never sent to a platform provider.

## crawl

One site per task, written to `site_cache` and never to a lead: the crawl role cannot read or write
lead tables. A URL shared by several leads is crawled once per search. Every domain's first URL is
released before any domain's second. A cached result is reused for 30 days (7 days for a site that
blocked the crawl or disallowed it in `robots.txt`).

The crawl fetches the home page, then the contact and about pages it links to, and extracts emails
and phones from `mailto:` and `tel:` links, JSON-LD and the visible text. It also keeps a short text
excerpt for scoring.

| Safeguard | What it does |
| --- | --- |
| Three-tier fetcher | Plain HTTP first; if the answer is a block page, again with browser impersonation. A third tier, a headless Chromium, exists in local mode only (`prospektor search --browser`, installed with `uv sync --extra browser`). |
| `robots.txt` | Fetched once per host and honoured for every page, with the user-agent token `Prospektor`. |
| SSRF guard | Only a public host name that resolves to public addresses is fetched. Each redirect hop is checked again, at most 5 hops. Bodies are cut at 2 MB. |
| Politeness | At most one request per domain every `PROSPEKTOR_CRAWL_DELAY_MS` (default 1000 ms) across every crawl worker, through a gate key in Redis, plus a lock so two workers never crawl the same URL at once. |
| Timeout | `PROSPEKTOR_CRAWL_TIMEOUT_S` (default 10 s) per request. |

## merge

Folds the cached site result into the lead's contacts. It is the only writer of crawled values. A
crawled address is kept only when it belongs to the business (its own domain, the domain its site
redirected to, or a public mail host); anything else, such as a web agency's address, is dropped. A
page listing many branches is matched to the lead's own branch. The suppression and personal-address
rules run again on what was added.

## enrich

One lead's email waterfall:

1. MX check of each address's domain, and the domain's mail set-up (provider, SPF, DMARC).
2. Verification of the addresses the lead already has, when the search asked for it.
3. The organisation's own enrichers, with its own keys.
4. The platform's email finders, cheapest first, until the lead has an address that satisfies the
   search. Found addresses are verified before they are attached.

A paid step whose provider is missing or refused its key is skipped, and the search ends `partial`
with that reason. The order, the stop condition and every provider are described in
[the waterfall](../providers/waterfall.md).

## score and opener

`score` rates the lead from 0 to 100 against the search's ideal-customer description, with reasons,
from the lead's fields and the crawled text. `opener` writes an outreach angle and an opening line for
a lead at or above the threshold. Both skip a lead that already has a result, so a retry does not pay
twice. With no AI provider configured the server leaves both stages out; local mode gives every lead
the rule-based score instead. See [scoring](../ai/scoring.md) and [writing](../ai/writing.md).

## finalize

Created by whichever worker closes the search's last open task. It waits for any task still running,
drops unverified addresses when the search asked for verified ones only, puts the leads in their
final order, sets the final status, settles the credits against the stored results, and starts the
organisation's next queued search.

| Status | Meaning |
| --- | --- |
| `done` | Every stage ran. |
| `partial` | The search kept its leads, but a paid step was unavailable, or it was cancelled with its results kept, or it was wound down by the scheduler. |
| `failed` | `plan` or `resolve` failed for good. |
| `cancelled` | Cancelled without keeping its results; its leads are deleted. |

## deliver

- **API and dashboard.** Leads are readable from `GET /api/v2/searches/{id}/leads` as soon as
  `resolve` has stored them, and from `GET /api/v2/leads` across searches.
- **CSV.** `GET /api/v2/searches/{id}/export.csv` streams an ended search of up to
  `PROSPEKTOR_EXPORT_SYNC_ROWS` (default 10,000) leads.
- **Export files.** `POST /api/v2/exports` builds a CSV or JSON Lines file with `export.build` on
  the `sync` queue, stores it in the object store and deletes it after 7 days.
- **Lists and share links.** Leads from several searches can be saved in a list; a share link is a
  secret address to one search's or one list's results.
- **Push targets.** `sync.plan` and `sync.run_batch` push leads to HubSpot, Apollo, Clay or a
  webhook. See [integrations](../integrations/index.md).
- **Local mode.** The CLI writes CSV or JSON; the MCP server returns the leads to the assistant.

## Provenance

Every stored value records where it came from.

| Where | Fields |
| --- | --- |
| `lead_contacts` (one row per email, phone, website or social) | `source` (`overture`, `site_crawl`, a finder's name, an integration), `page_url` and `method` (`jsonld`, `mailto`, `cfemail`, `text`, `tel`) for crawled values, `fetched_at`, `source_release`, `confirmed_on_site`, `key_scope` (`platform` or `customer`) and `connection_id` for values fetched with an organisation's own key, `verification`, `verified_at` and `verified_by` |
| `lead_sources` (one row per source record behind a lead) | `source`, `source_record_id`, `source_release`, `match_rule` and `match_score` from entity resolution |
| API (`/api/v2`) | each contact's `source`, `page`, `confirmed`, `fetched_at`, `key_owner` and, for emails, `kind`, `mx`, `verification` and `verified_at`; each lead's `sources` |
| CSV | `email_sources`, `email_fetched`, `phone_sources`, `phone_fetched`, `email_verified`; the CLI's CSV adds `email_verified_by` |
| MCP server | each contact's `source`, `page` and, for emails, `kind`, `mx`, `verification` and `verified_by` |

Values fetched with an organisation's own key are stored for that organisation only, never in a
shared cache, and are deleted when the organisation purges that source.
