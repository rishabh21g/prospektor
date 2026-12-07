---
title: Self-hosting
description: What a Prospektor deployment is made of, what it needs, and which way to run it.
---

You can run the whole of Prospektor on your own server: the web app, the API, the workers and the
database. This section covers installing it, configuring it, keeping it up to date and keeping it safe.

## What a deployment consists of

Three published images and two stock ones:

| Image | Runs as | Purpose |
|---|---|---|
| `ghcr.io/rishabh21g/prospektor` | `migrate`, `api`, `worker-search`, `worker-crawl`, `worker-enrich`, `scheduler` | The Python package. `PROSPEKTOR_ROLE` picks what a container runs. |
| `ghcr.io/rishabh21g/prospektor-web` | `web` | The site, the dashboard and these docs, on port 3220. |
| `ghcr.io/rishabh21g/prospektor-backup` | `backup` | Postgres 16 tools plus `pk-backup`: nightly dumps and a restore drill. |
| `postgres:16` | `postgres` | Everything durable: accounts, searches, leads, credits. |
| `redis:7` | `redis` | The task queues, rate limits and live search events. |

One Python image serves six roles:

| `PROSPEKTOR_ROLE` | Runs | Port |
|---|---|---|
| `api` | The HTTP API under `/api/v2` | 8220 |
| `worker-search` | The `search` queue: discovery, entity resolution, merge | none |
| `worker-crawl` | The `crawl` queue: fetches business websites | none |
| `worker-enrich` | The `enrich` and `sync` queues: MX checks, email finding and verification, AI scoring, exports, pushes to CRMs | none |
| `scheduler` | Sweeps, the reconciler, export expiry, the places-lake ingest | none |
| `migrate` | `prospektor-admin db bootstrap`, then `prospektor-admin db upgrade`, then exits | none |

A command given to the container runs instead of the role, for example
`docker run --rm ghcr.io/rishabh21g/prospektor prospektor-admin --help`. An empty or unknown role exits
with status 64.

```text
                  https://leads.example.com
                            |
                     reverse proxy (TLS)
                 /api/*  |          |  everything else
                         v          v
                   api :8220     web :3220
                      |   \
            Postgres 16    Redis 7  <---  worker-search, worker-crawl,
                 ^                         worker-enrich, scheduler
                 |
              backup
```

The web app and the API must share one host: the session cookie is `__Host-pk_session`, which a browser
only sends back to the exact host that set it, over HTTPS.

For how the pieces work together, see the [architecture overview](../architecture/overview.md).

## Requirements

- A Linux server with Docker Engine and the Compose plugin. The images are built for `linux/amd64` and
  `linux/arm64`.
- 4 GB of RAM runs everything, including Postgres and Redis. At rest the stack uses about 1 GB; the
  container memory limits in `compose.yml` add up to about 4 GB.
- A domain name pointed at the server, and ports 80 and 443 open, for HTTPS.
- Disk: room for Postgres, the nightly dumps (14 days by default) and, if you turn on the places lake,
  10 GB or more free for its ingest.

Provider keys (Google Places, email finders and verifiers, an AI model) are optional. Without any,
searches use Overture places and the crawl, and the AI features fall back to rule-based scores and
template drafts.

## Choose how to run it

| Option | Use it when | Guide |
|---|---|---|
| Docker Compose on one VPS | You want the shortest path: one file, one command. | [Docker Compose](./docker-compose.md) |
| Dokploy, one application per service | You already run Dokploy, or want its UI for domains, logs and redeploys. | [Dokploy](./dokploy.md) |

Both run the same images with the same variables. Each service's own variable list is in
`deploy/services/<service>.env.example`.

## The rest of this section

- [Preparing a VPS](./vps.md): a fresh Ubuntu server, the firewall, Docker and a Caddy reverse proxy.
- [Configuration](./configuration.md): every environment variable, its default and which service reads it.
- [Upgrades and backups](./upgrades-and-backups.md): release tags, upgrading, the backup service, the
  restore drill and a full restore.
- [Security](./security.md): secrets, key rotation, database roles, cookies and the SSRF guard.
- [Scaling](../architecture/scaling.md): more workers, more replicas and when to split the machine.
