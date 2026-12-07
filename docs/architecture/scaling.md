---
title: Scaling
description: How each service scales, how to budget Postgres connections and Redis memory, what the places lake needs on disk, and how much memory the stack uses.
---

The default `compose.yml` runs the whole stack on one 4 GB machine. Every service except the
scheduler scales on its own: add `api` replicas for requests, and add worker replicas or raise their
concurrency for the queue that is behind. Postgres connections, Redis memory and the lake's disk are
the limits to watch.

## The API

`api` keeps no state of its own between requests. Sessions are rows in Postgres, rate-limit buckets
are in Redis, and live search events come through Redis pub/sub, so any replica can serve any
request and stream any search. Scale it two ways:

- **Processes per container.** `PROSPEKTOR_API_WORKERS` sets the uvicorn worker processes (compose
  default 1).
- **Replicas.** Run more `api` containers behind the reverse proxy.

Two things are per process or per host:

- Each process accepts at most `PROSPEKTOR_SSE_MAX_STREAMS` (default 500) open event streams.
- Export files are served from the `objects` volume, which `api`, `worker-enrich` and `scheduler`
  all mount. The object store is a local directory, so replicas on different hosts need that
  directory on a shared filesystem.

## The workers

Each queue scales independently. Its capacity is replicas × concurrency per replica.

```sh
docker compose up -d --scale worker-crawl=3      # three crawl processes
```

| Service | Concurrency variable (`.env`) | Default | What limits it |
| --- | --- | --- | --- |
| `worker-search` | `PROSPEKTOR_SEARCH_CONCURRENCY` | 4 | Memory: `resolve` reads the lake with DuckDB, at most `PROSPEKTOR_SEARCH_HEAVY_CONCURRENCY` (2) at once per process |
| `worker-crawl` | `PROSPEKTOR_CRAWL_CONCURRENCY` | 16 | Network and politeness: one request per domain per second across all crawl workers |
| `worker-enrich` | `PROSPEKTOR_ENRICH_CONCURRENCY` (enrich), `PROSPEKTOR_SYNC_CONCURRENCY` (sync) | 8, 2 | Provider rate limits, held fleet-wide in Redis, so more replicas never exceed a provider's limit |
| `scheduler` | `PROSPEKTOR_SCHEDULED_CONCURRENCY` | 2 | Always one replica |

The [fairness windows](./queues-and-workers.md#fairness-between-organisations) cap how much one
organisation can have in flight: 20 crawl tasks (80 while the crawl queue is nearly empty), 40
enrich tasks. More crawl capacity than 80 speeds up one organisation's search only if you also raise
`PROSPEKTOR_CRAWL_ORG_WINDOW_MAX`; it does help several organisations at once.

**Run exactly one scheduler.** A second one waits behind the leader lock and does nothing until the
first stops, so it costs memory and buys only a faster takeover. `compose.yml` pins
`replicas: 1`.

## Sizing

A crawl waits on the network, not the CPU: one site at a time is spaced by the politeness delay, so
speed comes from crawling many sites at once. Raise `PROSPEKTOR_CRAWL_CONCURRENCY` first, then the
enrich queue; search work is memory-bound and grows last.

| Machine | Crawl | Enrich, sync | Search | API workers | Crawl memory | Also set |
| --- | --- | --- | --- | --- | --- | --- |
| 2 vCPU / 4 GB (the defaults) | 16 | 8, 2 | 4 | 1 | 512M | |
| 4 vCPU / 8 GB | 32 | 12, 3 | 6 | 2 | 768M | `PROSPEKTOR_CRAWL_ORG_WINDOW=32` |
| 8 vCPU / 16 GB, or a laptop with 10 cores / 24 GB | 48 | 16, 4 | 8 | 2 | 1G | `PROSPEKTOR_CRAWL_ORG_WINDOW=48`, `PROSPEKTOR_WORKER_ENRICH_MEMORY=512M` |

One organisation's search keeps at most `PROSPEKTOR_CRAWL_ORG_WINDOW` crawl tasks queued, so raise it
with the crawl concurrency, or one search cannot use the extra capacity.

## Postgres connections

Each process keeps its own connection pool:

| Service | Processes | Pool per process | Up to |
| --- | --- | --- | --- |
| `api` | `PROSPEKTOR_API_WORKERS` × replicas | `PROSPEKTOR_DB_POOL_SIZE` (10) + `PROSPEKTOR_DB_MAX_OVERFLOW` (10) | 20 per process |
| `worker-search`, `worker-crawl`, `worker-enrich`, `scheduler` | 1 per replica | 5 + 10 (SQLAlchemy defaults; no variable) | 15 per process |
| `migrate`, `backup`, `prospektor-admin` | short-lived | 1 | 1 each |

Add it up and keep the total under the server's limit. `compose.yml` starts Postgres with
`max_connections=80`, and Postgres keeps 3 of those for superusers by default. The default stack:

```text
api             1 process  x 20 = 20
worker-search   1 process  x 15 = 15
worker-crawl    1 process  x 15 = 15
worker-enrich   1 process  x 15 = 15
scheduler       1 process  x 15 = 15
                                  --
ceiling                           80   (77 available to the application roles)
```

The ceiling is reached only when every pool is full at once. In practice a worker holds about one
connection per task in flight, so the default stack stays far below it. When you add replicas or API
processes, recompute the ceiling and raise `-c max_connections=` in the `postgres` service's
`command` in `compose.yml` (or the managed server's setting) to match. Each connection costs Postgres
memory, so raise `PROSPEKTOR_POSTGRES_MEMORY` with it.

## Redis

Redis runs with `--maxmemory ${PROSPEKTOR_REDIS_MAXMEMORY:-192mb}` and
`--maxmemory-policy noeviction`, inside a container limited to `PROSPEKTOR_REDIS_MEMORY` (256M).

- **Why `noeviction`.** An evicting policy would silently delete queue entries. With `noeviction` a
  full Redis refuses new writes with an error instead: a send fails loudly, the task row stays in
  Postgres, and the reconciler re-sends it once there is room.
- **What fills it.** Acknowledged messages stay in a stream until its length cap trims them
  (500,000 entries for `crawl` and `enrich`, 100,000 for `sync`), so memory grows with the number of
  tasks run, then levels off. Rate-limit buckets, crawl gates, progress counters and AI job records
  all expire on their own.
- **Sizing.** Watch `used_memory` (`docker compose exec redis redis-cli info memory`). Raise
  `PROSPEKTOR_REDIS_MAXMEMORY` before it is reached, and keep `PROSPEKTOR_REDIS_MEMORY` at least
  64 MB above it: the append-only file rewrite needs room of its own.

## The places lake

The lake lives under `/cache/lake` on the `lake-cache` volume, shared by `worker-search` (which reads
it and extracts the Overture places of each new region) and `scheduler` (which ingests bulk
sources). Both must see the same volume, so they run on the same host or on a shared filesystem.

| Setting | Default | Notes |
| --- | --- | --- |
| `PROSPEKTOR_LAKE_SOURCES` | empty | Bulk sources to ingest: `alltheplaces`, `foursquare_os`. Empty: searches read Overture alone. |
| `PROSPEKTOR_LAKE_COUNTRIES` | empty | Two-letter country codes to ingest. |
| `PROSPEKTOR_LAKE_MIN_FREE_GB` | 10 | An ingest stops, to be retried the next day, with less than this free on the lake's disk. |
| `PROSPEKTOR_SCHEDULER_MEMORY` | 320M | Raise to 1024M before ingesting AllThePlaces: each build is a 2.6 GB download. |

Overture extracts grow with the number of distinct regions searched. Leave room on the volume for
them and for one full ingest on top of the lake's current size.

## Managed Postgres and Redis

You can replace the bundled `postgres` and `redis` containers with managed services.
`deploy/services/databases.env.example` lists the settings they need:

- **Postgres 16.** A superuser (or a login allowed to create roles) for `migrate`'s bootstrap step,
  given as `PROSPEKTOR_DB_BOOTSTRAP_URL`. `migrate` creates the four application roles; every
  other service then logs in as its own role through its own `PROSPEKTOR_DATABASE_URL`.
- **Redis 7.** A password, append-only persistence and `maxmemory-policy noeviction`. A managed
  Redis that evicts keys is not safe for the queues. Every Python service takes
  `PROSPEKTOR_REDIS_URL`.

`compose.yml` builds those URLs for the bundled containers. With managed databases, set them per
service from `deploy/services/<service>.env.example`, for example as separate applications in
[Dokploy](../self-hosting/dokploy.md).

## Memory

Measured at rest on the default stack, next to the limits `compose.yml` sets (each limit is a
`PROSPEKTOR_*_MEMORY` variable in `.env.example`):

| Service | At rest | Limit | Variable |
| --- | --- | --- | --- |
| `api` | 178 MB | 512M | `PROSPEKTOR_API_MEMORY` |
| `worker-search` | 257 MB | 768M | `PROSPEKTOR_WORKER_SEARCH_MEMORY` |
| `worker-crawl` | 151 MB | 384M | `PROSPEKTOR_WORKER_CRAWL_MEMORY` |
| `worker-enrich` | 151 MB | 320M | `PROSPEKTOR_WORKER_ENRICH_MEMORY` |
| `scheduler` | 139 MB | 320M | `PROSPEKTOR_SCHEDULER_MEMORY` |
| `web` | 65 MB | 384M | `PROSPEKTOR_WEB_MEMORY` |
| `postgres` | 86 MB | 768M | `PROSPEKTOR_POSTGRES_MEMORY` |
| `redis` | 20 MB | 256M | `PROSPEKTOR_REDIS_MEMORY` |
| `backup` | | 128M | `PROSPEKTOR_BACKUP_MEMORY` |
| `migrate` (runs, then exits) | | 256M | `PROSPEKTOR_MIGRATE_MEMORY` |
| **Total** | **about 1.05 GB** | | |

The limits are ceilings, not reservations: they add up to about 3.8 GB for the long-running
services, and they rarely peak together. A 4 GB VPS runs the whole stack with the default
concurrency. Before you raise concurrency, raise the matching memory limit, and watch
`docker stats` under a real search. See [Docker Compose](../self-hosting/docker-compose.md) and
[configuration](../self-hosting/configuration.md).
