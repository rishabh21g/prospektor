---
title: Dokploy
description: Run Prospektor on Dokploy with managed databases and one application per service.
---

[Dokploy](https://dokploy.com) runs containers on your own server with a UI for domains, HTTPS,
environment variables and redeploys. This page sets Prospektor up as one Dokploy project: two managed
databases and one application per service, all from the published images. Every value each service
needs is in `deploy/services/<service>.env.example`; this page says which file goes where.

## The project

Create one project, for example `prospektor`, and add these to it:

| Kind | Name (suggested) | Image | `PROSPEKTOR_ROLE` | Env file |
|---|---|---|---|---|
| Postgres database | `postgres` | Postgres 16 | | `databases.env.example` |
| Redis database | `redis` | Redis 7 | | `databases.env.example` |
| Application | `migrate` | `ghcr.io/rishabh21g/prospektor:<version>` | `migrate` | `migrate.env.example` |
| Application | `api` | `ghcr.io/rishabh21g/prospektor:<version>` | `api` | `api.env.example` |
| Application | `worker-search` | `ghcr.io/rishabh21g/prospektor:<version>` | `worker-search` | `worker-search.env.example` |
| Application | `worker-crawl` | `ghcr.io/rishabh21g/prospektor:<version>` | `worker-crawl` | `worker-crawl.env.example` |
| Application | `worker-enrich` | `ghcr.io/rishabh21g/prospektor:<version>` | `worker-enrich` | `worker-enrich.env.example` |
| Application | `scheduler` | `ghcr.io/rishabh21g/prospektor:<version>` | `scheduler` | `scheduler.env.example` |
| Application | `web` | `ghcr.io/rishabh21g/prospektor-web:<version>` | | `web.env.example` |
| Application | `backup` | `ghcr.io/rishabh21g/prospektor-backup:<version>` | | `backup.env.example` |

Use the same `<version>` tag on every application, for example `0.2.0`. For each application, choose
Docker as the source and enter the image name with its tag.

Dokploy puts everything in a project on one Docker network, and each service is reachable by the
internal host name Dokploy shows on its page. The env files use `postgres`, `redis` and `api` as host
names; replace them with the internal names of your database and application services.

## 1. The databases

**Postgres 16.** Create a Postgres database with version 16, database name `prospektor` and a password
from `openssl rand -hex 24`. The user Dokploy creates is the database's superuser. Prospektor needs it
once per deploy, for `migrate`'s bootstrap step, and for the backup service.

**Redis 7.** Create a Redis database with version 7 and a password from `openssl rand -hex 24`. Redis
holds the task queues, so it must never evict a key. Set its command in the database's advanced
settings to:

```sh
redis-server --requirepass <password> --appendonly yes --appendfsync everysec --maxmemory 192mb --maxmemory-policy noeviction
```

With `noeviction`, a full Redis refuses new writes, which shows up as errors, instead of silently
dropping queued tasks.

Each Python service then uses:

```sh
PROSPEKTOR_REDIS_URL=redis://:<redis password>@<redis internal host>:6379/0
```

## 2. Secrets

Generate these once and keep them in a password manager. The same value goes into every application
that lists the variable.

```sh
openssl rand -base64 32                  # PROSPEKTOR_SECRET_KEY            (api)
echo "k1:$(openssl rand -base64 32)"     # PROSPEKTOR_CREDENTIALS_KEYS      (api, worker-search, worker-enrich)
openssl rand -hex 24                     # PROSPEKTOR_DB_API_PASSWORD       (migrate, api)
openssl rand -hex 24                     # PROSPEKTOR_DB_WORKER_PASSWORD    (migrate, worker-search, worker-enrich)
openssl rand -hex 24                     # PROSPEKTOR_DB_CRAWL_PASSWORD     (migrate, worker-crawl)
openssl rand -hex 24                     # PROSPEKTOR_DB_ADMIN_PASSWORD     (migrate, scheduler)
openssl rand -base64 32                  # PROSPEKTOR_BACKUP_ENCRYPTION_KEY (backup, only with an off-site copy)
```

Each service logs in to Postgres as its own role:

| Service | Login in `PROSPEKTOR_DATABASE_URL` |
|---|---|
| `api` | `prospektor_api` |
| `worker-search`, `worker-enrich` | `prospektor_worker` |
| `worker-crawl` | `prospektor_crawl` |
| `scheduler`, `migrate` | `prospektor_admin` |

## 3. `migrate`: run it before every deploy

`migrate` creates the database roles that are missing, then migrates the schema, then exits 0. Run it
first on a new install and before every upgrade of the other applications.

Its environment, from `migrate.env.example`:

```sh
PROSPEKTOR_ROLE=migrate
PROSPEKTOR_DATABASE_URL=postgresql+psycopg://prospektor_admin:<admin password>@<postgres host>:5432/prospektor
PROSPEKTOR_DB_BOOTSTRAP_URL=postgresql+psycopg://<superuser>:<superuser password>@<postgres host>:5432/prospektor
PROSPEKTOR_DB_API_PASSWORD=...
PROSPEKTOR_DB_WORKER_PASSWORD=...
PROSPEKTOR_DB_CRAWL_PASSWORD=...
PROSPEKTOR_DB_ADMIN_PASSWORD=...
```

`PROSPEKTOR_DB_BOOTSTRAP_URL` must be a superuser login, because creating roles needs one. Once the
roles exist you can remove it; the bootstrap step then only checks them with the admin login.

A Dokploy application restarts a container that exits, and a migration should run once. Either set the
`migrate` application's restart policy to `on-failure` (in its Swarm settings) so a successful run
stays stopped, or run the same image once from the server's shell on the project's network:

```sh
docker run --rm --network dokploy-network --env-file migrate.env ghcr.io/rishabh21g/prospektor:0.2.0
```

Both steps are safe to repeat. Check the logs: the last lines report the upgrade to the newest
revision. If `migrate` fails, do not deploy the other applications; the old ones keep running on the
old schema.

## 4. The API and the web app

**`api`**: environment from `api.env.example`. Set `PROSPEKTOR_PUBLIC_ORIGIN` to the site's https
origin, the two secrets, and the database and Redis URLs. Mount the `/data/objects` volume and the
places lake's `/cache` volume (see [Volumes](#volumes)). The image listens on port 8220 and has a health check on `/api/v2/ready`.

**`web`**: environment from `web.env.example`. Set `PROSPEKTOR_API_INTERNAL_URL` to the API's internal
address, `http://<api internal host>:8220`; server-rendered pages call the API there. The
`NEXT_PUBLIC_*` variables in that file are build arguments: they have no effect on the published image.

The web image also forwards `/api` to the API on its own, to the address compiled in at build time
(`http://api:8220`). That forward is a fallback for when no proxy rule routes `/api`; with the domain
entries below, it is never used.

## 5. Domains and HTTPS

The dashboard and the API must be served from one host over HTTPS, because the session cookie is
`__Host-pk_session`. Add two domain entries on the same host:

| Application | Host | Path | Container port | Strip path | HTTPS |
|---|---|---|---|---|---|
| `api` | `leads.example.com` | `/api` | 8220 | off | on, Let's Encrypt |
| `web` | `leads.example.com` | `/` | 3220 | | on, Let's Encrypt |

Do not strip the path: the API serves `/api/v2` itself. Dokploy's proxy gives the longer path
priority, so `/api` wins over `/`. Point the domain's DNS `A` record at the server before you add the
entries, so the certificate can be issued.

Check the routing:

```sh
curl -fsS https://leads.example.com/api/v2/ready    # {"status":"ok"}
```

## 6. Workers and the scheduler

| Application | Env file | Volume |
|---|---|---|
| `worker-search` | `worker-search.env.example` | `/cache` (places lake) |
| `worker-crawl` | `worker-crawl.env.example` | none |
| `worker-enrich` | `worker-enrich.env.example` | `/data/objects` (export files) |
| `scheduler` | `scheduler.env.example` | `/data/objects` and `/cache` |

None of them has a port or a domain. Provider keys go on `worker-enrich` (email finders, verifiers, AI,
website search) and `worker-search` (Google Places, website search switch); see
[Configuration](./configuration.md) for the complete list.

Run exactly one `scheduler`. A second one waits behind the leader lock and does nothing.

Operator commands (`prospektor-admin org|user|key|credits|search …`) run in the `scheduler`
application's terminal, because its login can work across organisations. Add
`PROSPEKTOR_PUBLIC_ORIGIN` to its environment too: the commands that print invitation and reset links
build them from it, and fall back to `http://localhost:3220` without it.

## 7. The backup service

Image `ghcr.io/rishabh21g/prospektor-backup:<version>`, environment from `backup.env.example`:

```sh
PGHOST=<postgres internal host>
PGUSER=<superuser>
PGDATABASE=prospektor
PGPASSWORD=<superuser password>
PROSPEKTOR_BACKUP_SCHEDULE=02:00
PROSPEKTOR_BACKUP_KEEP_DAYS=14
```

Mount a volume at `/backups`. The image's default command is the nightly loop; its health check fails
when no dump has succeeded in 26 hours. Add the six `PROSPEKTOR_BACKUP_S3_*` and
`PROSPEKTOR_BACKUP_ENCRYPTION_KEY` variables for an off-site copy. Run the drill from the application's
terminal after the first deploy; see [Upgrades and backups](./upgrades-and-backups.md#backups).

Dokploy's own database backups are an alternative for the dump itself, but they have no restore drill.

## Volumes

Three services share export files, and three share the places lake:

| Mount | Default variable | Shared by |
|---|---|---|
| `/data/objects` | `PROSPEKTOR_OBJECT_STORE_DIR=/data/objects` | `api` (serves files), `worker-enrich` (writes them), `scheduler` (expires them) |
| `/cache` | `PROSPEKTOR_LAKE_CACHE_DIR=/cache/lake` | `worker-search` (fetches regions), `scheduler` (ingests), `api` (counts businesses for an estimate) |
| `/backups` | | `backup` |

Separate applications share a volume only when they run on the same server and mount the same thing:
the same named volume (a volume mount with the same name in each application) or the same host
directory (a bind mount). The Python image runs as uid and gid 10001. A named volume takes that
ownership on first use; a host directory must be prepared:

```sh
sudo mkdir -p /srv/prospektor/objects /srv/prospektor/cache
sudo chown 10001:10001 /srv/prospektor/objects /srv/prospektor/cache
```

If `api` cannot see what `worker-enrich` wrote, export downloads fail. If it cannot see the lake, every
estimate says it has no count for the area.

## Scaling and redeploys

- Add replicas to `worker-search`, `worker-crawl` and `worker-enrich` as load grows. Tasks are
  leased and idempotent, so replicas share a queue safely. See
  [Scaling](../architecture/scaling.md).
- Keep `scheduler` at exactly one replica.
- `api` can run more replicas, or more processes per container with `PROSPEKTOR_API_WORKERS`.

A redeploy stops a container with SIGTERM. Workers then stop taking tasks and give running ones
`PROSPEKTOR_WORKER_GRACE_S` seconds (30 by default) before releasing them; unfinished tasks run again on
the new container. Give each service a stop grace period longer than that:

| Service | Stop grace period |
|---|---|
| `worker-crawl` | 90 s |
| `worker-search`, `worker-enrich`, `scheduler` | 60 s |
| `api`, `backup` | 30 s |
| `web` | 15 s |

Upgrade in this order: `migrate` first, then the other applications with the new tag. See
[Upgrades and backups](./upgrades-and-backups.md).

## Alternative: one Compose application

Dokploy can also run the repository's `compose.yml` as a single Compose application. Point it at the
repository (or paste the file), put the variables from `.env.example` in its environment tab, and add
two domains on the same host: service `api`, path `/api`, port 8220, no path stripping; and service
`web`, path `/`, port 3220. Postgres, Redis and the backup service then run inside the Compose
application, `migrate` runs before the rest on every deploy, and the volumes are shared without extra
setup. You give up per-service replicas and redeploys; see [Docker Compose](./docker-compose.md) for what
the file does.
