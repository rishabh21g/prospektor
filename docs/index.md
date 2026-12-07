---
title: Prospektor
description: Local business leads from a region and a category, with website, phone, email and where each value came from.
---

Prospektor takes a region and a business category, such as "dentists within 25 km of Leeds", and
returns a deduplicated list of the businesses there with their website, phone numbers and email
addresses. Places come from open datasets (Overture Maps by default). Contacts come from each
business's own website, crawled politely, and from email finders and verifiers you bring keys for.
Every value records where it came from and when. Optional AI steps score each lead against your
ideal customer and draft a first email that only states facts found on the lead's site.

## What you get per lead

| Field | Example |
| --- | --- |
| Name, category | Northside Dental, `dentist` |
| Address and position | 12 Park Row, Leeds, LS1 5HD, GB, `53.7997,-1.5492` |
| Website | `https://northsidedental.example` |
| Phones | `+44 113 496 0000`, source `https://northsidedental.example/contact`, fetched `2026-11-30` |
| Emails | `hello@northsidedental.example`, kind `generic`, MX `yes`, verification `ok` by `millionverifier` |
| Socials | Facebook, Instagram, LinkedIn links found on the site |
| Confidence, crawl status | `0.93`, `ok` |
| ICP score (optional) | `82`, with the reasons read off the site |
| Opener or draft (optional) | A short, grounded first email that passed the send gate |

Personal addresses (`jane.smith@…`) are dropped unless you ask for them, and a suppression list
keeps businesses that opted out out of every result.

## Four ways to run it

| Way | For | Start here |
| --- | --- | --- |
| Hosted web app | A map, a dashboard, teams, exports and integrations, without running anything | [Hosted](./getting-started/hosted.md) |
| MCP server | Asking Claude Code, Claude Desktop or Cursor for leads in plain words | [MCP](./getting-started/mcp.md) |
| CLI | A CSV or JSON file from one command, no account | [CLI](./getting-started/cli.md) |
| Self-hosted | Your own instance of the whole stack | [Self-hosting](./self-hosting/index.md) |

The CLI and the MCP server run the pipeline in-process: no database, no account, and keys come from
environment variables. The web app and the HTTP API run it on workers behind a queue; see the
[API quickstart](./getting-started/first-search.md).

## Architecture at a glance

```text
 browser ─► reverse proxy ─┬─ /      ─► web (Next.js, :3220)
                           └─ /api   ─► api (FastAPI, :8220, /api/v2)
                                          │
                              Postgres ◄──┼──► Redis (task queue)
                                 ▲        │        │
          ┌──────────────────────┼────────┴────────┼───────────────┐
          │                      │                 ▼               │
          │   worker-search   worker-crawl   worker-enrich   scheduler
          │   discover and    fetch sites,   MX, finders,    sweeps, expiry,
          │   resolve places  extract        verifiers, AI,  places-lake
          │        │          contacts       exports, pushes ingest
          │        ▼                                               │
          │   places lake (GeoParquet, DuckDB) ◄───────────────────┘
          └────────────────────────────────────────────────────────────
```

One Python image runs as every backend service; an environment variable picks the role. Read
[Architecture](./architecture/overview.md) for the request flow and [Pipeline](./architecture/pipeline.md)
for what each stage does.

## Where to go next

- [Bring your own keys](./providers/index.md): email finders, verifiers, discovery sources.
- [AI features](./ai/index.md): Anthropic, OpenAI or any compatible endpoint, including local models.
- [Integrations](./integrations/index.md): HubSpot, Apollo, Clay and signed webhooks.
- [HTTP API](./api/overview.md): authentication, idempotency, errors and the generated reference.
- [Contributing](./contributing/development.md): run the stack locally and add a provider.
