---
title: Glossary
description: Short definitions of the terms used across Prospektor's docs, API and code.
---

Terms are written as they appear in the product. Names in `code font` are exactly what you see in
the API, the database or the configuration.

## A to F

| Term | Meaning |
| --- | --- |
| **API key** | A secret for programs, starting `pk_live_`, stored only as a hash. It belongs to one organisation and has one or more scopes. See [API overview](../api/overview.md). |
| **API key scopes** | What a key may do: `read` (list and fetch searches, leads, exports), `write` (start searches, change data), `enrich` (single-company lookups at `/api/v2/enrich/company`). New keys get `read` and `write`. |
| **Bulk source** | A source published as a whole dataset and ingested into the places lake ahead of time: Overture, AllThePlaces, Foursquare OS Places. |
| **BYOK (own key)** | An organisation's own provider key, stored sealed in `connections` and used only for that organisation. What it returns is stored for that organisation only and never enters a shared cache. Calls with it are not charged credits. |
| **Catch-all** | A mail domain that accepts mail for any address, so a verifier cannot confirm the mailbox exists. Stored as the verification answer `catch_all`; the waterfall asks the next verifier. |
| **Category** | The kind of business a search looks for. Your text is resolved to one or more category codes. |
| **Confidence** | A 0 to 1 estimate that a place is real and open. Searches drop places below `min_confidence` (default 0.6). |
| **Connection** | An organisation's link to another product or provider: its credentials, settings and status. Table `connections`, id prefix `conn_`. |
| **Connector** | The code that adapts one source to Prospektor, declaring what it can do (`discover`, `enrich_place`, `find_email`, `verify_email`, `legal_entity`) and which credential it needs. See [adding a provider](../contributing/adding-a-provider.md). |
| **Credits** | The unit an organisation spends on searches, single-company lookups and drafts. Each cost is set by a `PROSPEKTOR_CREDITS_PER_*` variable and can be 0. See [data model](../architecture/data-model.md#credits). |
| **Draft** | A first cold email for one lead, written by the AI model from facts about the lead (a plain template when no model is configured) and checked by the draft gate. `POST /api/v2/leads/{id}/draft`; a model-written draft costs `draft` credits, a template costs none. See [writing](../ai/writing.md). |
| **Draft gate** | The deterministic check every drafted email passes before it is ready (`prospektor/ai/gate.py`): no spam or machine-sounding phrases, at most 150 words and one link, no placeholders, merge tags or HTML. |
| **Entity resolution** | Deciding that records from different sources describe the same business and merging them into one lead. Runs in the `resolve` stage. |
| **Export** | A CSV or JSON Lines file of a selection of leads (chosen ids, or everything matching a filter such as one search or one list), built on the `sync` queue and kept for 7 days. Id prefix `exp_`. |
| **Finder** | A provider that returns email addresses for a domain, such as Hunter or Icypeas. Asked only when a lead has no usable address. See [email finders](../providers/email-finders.md). |

## I to O

| Term | Meaning |
| --- | --- |
| **ICP** | Ideal customer profile: your plain-words description of who you sell to. A search with an ICP scores each lead against it. See [ICP from a website](../ai/icp-from-website.md). |
| **Integration** | See push target. |
| **Lead** | One business in one search's results: name, address, category, website, phones, emails, socials, confidence, and where each value came from. Id prefix `lead_`. |
| **Ledger** | `credit_ledger`: one append-only row per credit movement (`grant`, `reserve`, `release`, `settle`, `charge`, `refund`, `adjust`). An organisation's balance is the sum of its rows. |
| **List** | A named set of leads an organisation saved, from any number of searches. Id prefix `list_`. |
| **Live source** | A source called at search time instead of ingested, such as Google Places with an organisation's key. |
| **Local mode** | The CLI and the MCP server: the same pipeline in one process, with no database, queue, account or credits. Data stays under `PROSPEKTOR_HOME` (default `~/.prospektor`). |
| **MX check** | Looking up whether an email's domain has mail servers in DNS. A domain without them cannot receive mail. |
| **Opener** | An outreach angle and an opening line written for a lead that scored at or above the threshold (default 60). |
| **Organisation (org)** | The tenant. It owns searches, leads, lists, credits, connections and API keys; users belong to it as `owner`, `admin` or `member`. Id prefix `org_`. |

## P to Z

| Term | Meaning |
| --- | --- |
| **Personal address** | An email that looks like it belongs to a named person (`jane.smith@`), as opposed to a generic one (`info@`). Left out of results unless the search keeps personal addresses. |
| **Place** | One record of a business location in a source, before it becomes a lead. |
| **Place key** | A hash of a place's source record that identifies the same business across searches. Column `place_key`. |
| **Places lake** | The bulk place data on the server's disk: Parquet files per source, release and country, queried with DuckDB. |
| **Provenance** | Where a value came from: its `source`, when it was fetched, and for crawled values the page and extraction method. Every stored value has it. See [pipeline](../architecture/pipeline.md#provenance). |
| **Push target** | One of your own tools that leads can be sent to: HubSpot, Apollo, Clay, or any webhook. See [integrations](../integrations/index.md). |
| **Region** | Where a search looks: a place name or `lat,lng`, resolved to a centre and a bounding box, optionally with a radius in km. |
| **Reservation** | Credits held for a running search, taken from the balance at submit, trimmed once the leads are known, and settled against what was delivered when the search ends. |
| **Search** | A request for leads of a category in a region, and the background work that fulfils it. Id prefix `srch_`. |
| **Site cache** | `site_cache`: recent crawl results per URL, shared by every search, so a site is not fetched again for 30 days. |
| **Source** | Anything that supplies places or contact values: a bulk dataset, a live API, the site crawl (`site_crawl`), a finder or an integration. Each value records its source. |
| **Stage** | One step of a search: `plan`, `discover`, `resolve`, `finalize` once per search; `website`, `crawl`, `merge`, `enrich`, `score`, `opener` once per lead. See [pipeline](../architecture/pipeline.md). |
| **Suppression list** | Emails and domains that must never appear in results. Each organisation has its own list and a global list applies to everyone; values are stored as hashes. In local mode, `prospektor suppress` manages it. |
| **Task** | One stage of one search or lead, queued for a worker. Its durable state is a row in `search_tasks`. See [queues and workers](../architecture/queues-and-workers.md). |
| **Verifier** | A provider that checks whether an email address accepts mail, such as MillionVerifier. Answers: `ok`, `catch_all`, `invalid`, `disposable`, `unknown`. See [verifiers](../providers/verifiers.md). |
| **Waterfall** | The order in which a lead's email is checked and found: MX check, verification, the organisation's own enrichers, then platform finders cheapest first, stopping as soon as the lead has a usable address. See [the waterfall](../providers/waterfall.md). |
