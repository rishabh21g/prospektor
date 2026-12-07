---
title: Architecture overview
description: The services that make up a Prospektor deployment, what each one owns, and how one search travels from a request to leads on screen.
---

A self-hosted Prospektor is one Python image run in several roles, a Next.js web app, Postgres and
Redis. Postgres holds every durable fact: accounts, searches, leads, the credit ledger and the state
of every task. Redis carries the task queues and the short-lived coordination state. The CLI and the
MCP server run the same pipeline in a single process with neither.

## Services

```text
                         browsers and API clients
                                    |
                         reverse proxy (TLS, one host)
                  /api/...  |                    |  everything else
                            v                    v
              +----------------------+   +----------------------+
              | api                  |<--| web                  |
              | FastAPI, port 8220   |   | Next.js, port 3220   |
              | routes under /api/v2 |   | site and dashboard   |
              +----------------------+   +----------------------+
                   |            |
                   | SQL        | enqueue, rate limits, live events
                   v            v
              +----------+   +-------------------------------------+
              | Postgres |   | Redis                               |
              | 16       |   | queues: search, crawl, enrich,      |
              |          |   |         sync, scheduled             |
              +----------+   +-------------------------------------+
                   ^            |
                   | SQL        | consume
                   |            v
     +---------------+  +--------------+  +---------------+  +-------------+
     | worker-search |  | worker-crawl |  | worker-enrich |  | scheduler   |
     | queue: search |  | queue: crawl |  | enrich, sync  |  | scheduled   |
     +---------------+  +--------------+  +---------------+  +-------------+
            |                                    |              |      |
            v                                    v              v      v
     lake-cache volume                     objects volume (also mounted by api)
     places lake: Parquet read with DuckDB export files
```

| Service | Runs | Database role | Volumes |
| --- | --- | --- | --- |
| `api` | `prospektor-api-v2`: the HTTP API under `/api/v2` | `prospektor_api` | `objects` |
| `web` | The landing page, the dashboard and the docs | none (calls `api`) | none |
| `worker-search` | Plan, discover, resolve, merge and finalize | `prospektor_worker` | `lake-cache` |
| `worker-crawl` | Fetches business websites into the site cache | `prospektor_crawl` | none |
| `worker-enrich` | Email waterfall, scoring, openers, website search, exports, pushes to integrations | `prospektor_worker` | `objects` |
| `scheduler` | Repair sweeps, settlement, purges, export expiry, places-lake ingest | `prospektor_admin` | `objects`, `lake-cache` |
| `migrate` | Creates the database roles, then migrates the schema, then exits | superuser, then `prospektor_admin` | none |
| `postgres` | Postgres 16 | | `postgres-data` |
| `redis` | Redis 7, append-only, `noeviction` | | `redis-data` |
| `backup` | Nightly `pg_dump` of Postgres | superuser | `backups` |

`PROSPEKTOR_ROLE` picks what the Python image runs (`deploy/docker/entrypoint.sh`); a command passed
to the container runs instead. [Docker Compose](../self-hosting/docker-compose.md) shows the whole
stack, and [configuration](../self-hosting/configuration.md) lists the variables each service reads.

What lives where:

- **Postgres** holds every fact that must survive a restart. Each service logs in as its own role,
  and row-level security keeps one organisation's rows away from another's. See
  [data model](./data-model.md).
- **Redis** holds the queues (Taskiq on Redis Streams), the API's rate-limit buckets, the provider
  token buckets, the per-domain crawl gate, live search progress and the event channel the API
  streams from, AI job records, received integration webhooks waiting to be applied, and the
  scheduler's leader lock. Losing Redis loses no search work: the scheduler re-sends every task
  Postgres says is still owed.
- **The places lake** is Parquet files under `/cache/lake` on the `lake-cache` volume, queried with
  DuckDB. A search extracts the Overture places of its region there on first use. The scheduler
  ingests the bulk sources you list in `PROSPEKTOR_LAKE_SOURCES` (AllThePlaces, Foursquare OS Places).
- **The object store** is a local directory, `/data/objects` (`PROSPEKTOR_OBJECT_STORE_DIR`), on the
  `objects` volume. `worker-enrich` writes export files there, `api` serves them through short-lived
  signed links, and `scheduler` deletes them after 7 days.

## One search, end to end

The dashboard and an API client take the same path.

1. **Submit.** `POST /api/v2/searches` reaches `api` with a session cookie or an API key that has the
   `write` scope. In one transaction `api` checks the request, reserves credits, inserts the
   `searches` row with status `queued` and its `plan` row in `search_tasks`, and records the
   idempotency key. It answers `202 Accepted` with `Location: /api/v2/searches/{id}`, then puts a
   `search.run` message on the `search` queue.
2. **Plan.** `worker-search` claims the `plan` row. An organisation runs at most 3 searches at once
   (the `max_running_searches` org setting); a fourth waits its turn. The plan geocodes the region,
   resolves the categories, and pins the lake release the search reads.
3. **Discover.** A search that names a live source, such as Google Places with the organisation's own
   key, fetches it one page per task (`discover:<source>:<page>`).
4. **Resolve.** One task reads the places in the region from the lake, adds the live records, merges
   records that describe the same business, applies the suppression list and the limit, and stores
   the leads. It lowers the credit reservation to what that many leads can cost, then creates the
   first task of every lead.
5. **Per lead.** Each lead moves through its own tasks: `crawl` on `worker-crawl`, `merge` on
   `worker-search`, then `enrich`, `score` and `opener` on `worker-enrich`. A lead without a website
   can get a `website` task first. [Pipeline](./pipeline.md) describes each stage.
6. **Finalize.** When a search has no open task left, the last worker to finish creates its
   `finalize` task. It applies the final filters and order, sets the final status (`done`,
   `partial`, `failed` or `cancelled`), settles the credits against the stored results, and starts
   the organisation's next queued search.

While this runs, every stage writes events to `search_events` and publishes them on the Redis channel
`pk:evt:<search_id>`, and bumps live counters in Redis. The dashboard reads them from:

```text
GET /api/v2/searches/{id}/events    server-sent events: `status` frames for stored events,
                                    `progress` frames from the live counters, then `end`
GET /api/v2/searches/{id}/leads     readable once resolve has stored leads; `complete` turns
                                    true when the search ends
```

The event stream resumes from `Last-Event-ID`, sends a keep-alive every 15 seconds, and falls back to
polling Postgres when Redis is unavailable. Exports and pushes to your own tools run later, on the
`sync` queue. The [API overview](../api/overview.md) covers authentication and the full
[API reference](../api/overview.md#reference).

## Local mode: CLI and MCP server

`prospektor search` and the MCP server's tools call `find_leads` (`prospektor/core/pipeline.py`),
which runs the same stage functions in order inside one process (`prospektor/pipeline/local.py`):
plan, resolve, crawl and merge, enrich, score and opener, finalize. There is no Postgres, no Redis, no
organisation and no credits. Leads stay in memory; the caches, the Overture extracts and the
suppression list are files under `PROSPEKTOR_HOME` (default `~/.prospektor`). Provider keys come from
the environment. Local mode reads Overture only, has no website-search stage, and is the only mode
with the optional headless-browser crawl tier (`--browser`).
