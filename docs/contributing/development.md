---
title: Development
description: Set up the repository, run the stack and the tests locally, and change the API or the schema.
---

This page gets you from a fresh clone to a running stack and a green test suite. The pull request
checklist and the commit conventions are in [CONTRIBUTING.md](https://github.com/rishabh21g/prospektor/blob/main/CONTRIBUTING.md).

## Repository layout

| Path | What it holds |
| --- | --- |
| `prospektor/` | The Python package: CLI, MCP server, API, workers, scheduler. |
| `tests/` | Flat `test_*.py` files plus shared fakes and fixtures (`conftest.py`, `*_fakes.py`). |
| `web/` | The web app and the docs site: Next 16, Bun, Tailwind 4. |
| `deploy/` | Dockerfiles (`deploy/docker/`), the backup image, per-service env examples (`deploy/services/`). |
| `docs/` | These docs, and the OpenAPI snapshot `docs/api/openapi.json`. |
| `skills/` | The agent skill bundled with the Claude Code plugin (`skills/prospektor/SKILL.md`). |
| `.claude-plugin/` | The Claude Code plugin and marketplace manifests. |
| `compose.yml`, `compose.local.yml` | The self-hosted stack, and the overrides for a developer's machine. |

Inside `prospektor/`:

| Package | Responsibility |
| --- | --- |
| `core/` | The local pipeline, the Pydantic models, accounts (`identity/`), the credit ledger (`credits/`), suppression, provider keys, pure helpers. |
| `discovery/` | Region geocoding (Nominatim), place suggestions (Photon), Overture reads, categories. |
| `crawl/` | The three-tier fetcher, robots.txt, politeness, the SSRF guard, contact extraction. |
| `ai/` | The provider-neutral model client, ICP scoring, drafted emails, ICP from a website. |
| `verify/` | Email verifiers (MillionVerifier, ZeroBounce, NeverBounce) and the verifier chain. |
| `pipeline/` | A search in stages: discovery, crawl, finding, verification, enrichment. |
| `workers/` | The queue handlers per stage, the runtime, and the scheduler. |
| `tasks/` | The task queue (Taskiq on Redis): queues, messages, the `prospektor-worker` entry point. |
| `storage/` | Postgres implementations of what the pipeline and the API need. |
| `db/` | SQLAlchemy models, Alembic migrations, database roles, `prospektor-admin db`. |
| `sources/` | The connector framework: specs, the registry, bulk and live connectors, email finders. |
| `lake/` | The places lake: per-source Parquet layers queried with DuckDB. |
| `resolution/` | Entity resolution at search time: one business from several source records. |
| `taxonomy/` | The canonical category tree and each source's mapping into it. |
| `websearch/` | Finding a lead's missing website through a web-search API (Serper, Brave). |
| `integrations/` | Push targets (HubSpot, Apollo, Clay, webhook), field mapping, inbound events. |
| `interfaces/api_v2/` | The FastAPI app under `/api/v2`. |
| `interfaces/mcp_server.py` | The MCP server on stdio. |
| `cli.py` | The `prospektor` CLI (local, no account). |
| `admin_cli.py` | The `prospektor-admin` operator CLI. |

## Prerequisites

- [uv](https://docs.astral.sh/uv/). Python 3.14 is required; `uv sync` downloads it if you do not have it.
- [Bun](https://bun.sh/) for the web app.
- [Docker](https://docs.docker.com/get-docker/) for Postgres and Redis, which the database tests and the local stack need.

## Set up and test

```sh
uv sync                              # the dev group includes the `server` extra
uv sync --extra browser              # optional: the Playwright fetch tier
uv run playwright install chromium   # only with the browser extra
uv run pytest -q
uv run ruff check prospektor tests
```

Without a database, the tests that need Postgres or Redis skip. Run them before you open a pull
request that touches storage, workers or the API (see [Database and Redis tests](#database-and-redis-tests)).

There is a pre-commit config with ruff and gitleaks: `pip install pre-commit && pre-commit install`.
The code is linted, not formatted: do not run `ruff format` over it.

## Run the stack locally

`compose.local.yml` publishes Postgres on `127.0.0.1:5492`, Redis on `127.0.0.1:6392` and the API on
`127.0.0.1:8221`, and lets the session cookie work over plain HTTP. Never deploy it.

```sh
cp .env.example .env    # generate the secrets it lists; set PROSPEKTOR_PUBLIC_ORIGIN=http://localhost:3220
```

### Everything in containers

```sh
docker compose -f compose.yml -f compose.local.yml up -d --build
```

Open http://localhost:3220. The `migrate` service creates the database roles and the schema before
the API starts. The backup service is left out (it sits behind the `backup` profile in this file).

### Code on the host

Start only Postgres and Redis:

```sh
docker compose -f compose.yml -f compose.local.yml up -d postgres redis
```

Code on the host logs in as the Postgres superuser and takes a service's role with
`PROSPEKTOR_DATABASE_ROLE`. Put the shared settings in `.env.dev` (git-ignored, like every `.env.*`):

```sh
PROSPEKTOR_ENV=dev
PROSPEKTOR_PUBLIC_ORIGIN=http://localhost:3220
PROSPEKTOR_COOKIE_SECURE=false
PROSPEKTOR_SECRET_KEY=<same as in .env>
PROSPEKTOR_CREDENTIALS_KEYS=<same as in .env>
PROSPEKTOR_DATABASE_URL=postgresql+psycopg://prospektor:<postgres password>@127.0.0.1:5492/prospektor
PROSPEKTOR_REDIS_URL=redis://:<redis password>@127.0.0.1:6392/0
PROSPEKTOR_API_PORT=8221
PROSPEKTOR_OBJECT_STORE_DIR=/absolute/path/for/export/files
PROSPEKTOR_LAKE_CACHE_DIR=/absolute/path/for/the/places/lake
PROSPEKTOR_EMAIL_MODE=log
```

- `PROSPEKTOR_COOKIE_SECURE=false` is accepted only with `PROSPEKTOR_ENV=dev`. The session cookie is
  then named `pk_session` instead of `__Host-pk_session`.
- The object store and lake directories default to `/data/objects` and `/cache/lake`, which exist
  only in the containers.
- `PROSPEKTOR_EMAIL_MODE=log` writes outgoing account emails (verification, password reset) to the
  API log instead of dropping them.

Load the file in each terminal, migrate once, then start each process in its own terminal:

```sh
set -a; . ./.env.dev; set +a

uv run prospektor-admin db upgrade

PROSPEKTOR_DATABASE_ROLE=prospektor_api uv run prospektor-api-v2
PROSPEKTOR_DATABASE_ROLE=prospektor_worker uv run prospektor-worker --queues search --module prospektor.workers.search
PROSPEKTOR_DATABASE_ROLE=prospektor_crawl uv run prospektor-worker --queues crawl --module prospektor.workers.crawl
PROSPEKTOR_DATABASE_ROLE=prospektor_worker uv run prospektor-worker --queues enrich,sync \
  --module prospektor.workers.enrich --module prospektor.workers.website \
  --module prospektor.workers.exports --module prospektor.integrations.push \
  --module prospektor.integrations.inbound --module prospektor.integrations.pull \
  --module prospektor.workers.source_purge
PROSPEKTOR_DATABASE_ROLE=prospektor_admin uv run prospektor-scheduler
```

These are the same commands the containers run (`deploy/docker/entrypoint.sh`). Run one scheduler,
never two. The queues and what each worker does are described in
[queues and workers](../architecture/queues-and-workers.md).

Then the web app, in a terminal without `.env.dev` loaded:

```sh
cd web
bun install
bun run dev     # http://localhost:3220
```

`next dev` forwards `/api/*` to `http://127.0.0.1:8221`; set `PROSPEKTOR_API_INTERNAL_URL` to point
it elsewhere. Outside production the web app reads the session cookie as `pk_session`, matching the
API. The docs site is served from the same app at http://localhost:3220/docs, built from `docs/`.

### Web app without a backend

For UI work, the web app can answer `/api/v2` from in-memory fixtures:

```sh
cd web
bun run dev:mock
```

This sets `PROSPEKTOR_API_MOCK=1`. The browser still calls `/api/v2`; the rewrite sends it to the
mock routes under `web/app/mock/api/v2/`. State lives in memory and resets when the server restarts.

### Web checks

```sh
bun run typecheck   # tsc --noEmit
bun run lint        # eslint
bun run test        # vitest run
bun run build       # next build
```

The web app runs on Next 16, which differs from older Next.js versions. Read `web/AGENTS.md` and the
guides in `web/node_modules/next/dist/docs/` before changing it.

## Database and Redis tests

The tests that need Postgres or Redis run when two variables are set. With the local Postgres and
Redis from above:

```sh
export PROSPEKTOR_TEST_DATABASE_URL=postgresql+psycopg://prospektor:<postgres password>@127.0.0.1:5492/prospektor
export PROSPEKTOR_TEST_REDIS_URL=redis://:<redis password>@127.0.0.1:6392/1
uv run pytest -q
```

The Postgres fixtures create a scratch database (`pk_test_<random>`) on that server and drop it
afterwards; they never touch the database the URL names. The Redis tests write under a throwaway key
prefix and delete it. Use a separate Redis database number (`/1`) from the one the local stack uses.

CI runs the same suite against `postgres:16` and `redis:7` (see [releases](./releases.md#ci)).

## Test rules

- Tests never touch the network. Use `httpx.MockTransport` for HTTP, `tmp_path` as the data
  directory, `monkeypatch` for the environment, and the fakes in `tests/` (`sources_fakes.py`,
  `google_fakes.py`, `apollo_fakes.py`, `ai_fakes.py`, `identity_fakes.py`).
- Never point a test at `~/.prospektor` or `PROSPEKTOR_HOME`; use `tmp_path`.
- Data crossing a boundary (HTTP, the queue, the database, a provider) is a Pydantic model.
- Pure helpers stay pure; I/O lives at the edges (fetching, DNS, provider clients, storage).
- Every behaviour change comes with a test. A bug fix starts with a test that fails without it.

[Adding a provider](./adding-a-provider.md) shows the `httpx.MockTransport` pattern for each kind of provider.

## Changing the API

The API's access rules are written down in `tests/api_v2_contract.py`: one `Endpoint` row per route
with its authentication (`none`, `S` for session only, `S·K` for session or API key), the lowest
organisation role, the API key scope, and whether it honours `Idempotency-Key` or takes
`include_total`. `tests/test_api_v2_openapi.py` compares the mounted routes with this table, so a new
route, or a route whose access changes, needs its row added or changed in the same pull request.

The committed OpenAPI document `docs/api/openapi.json` must equal what the app generates; a test
fails when it is stale. After an API change:

```sh
uv run python -m prospektor.interfaces.api_v2.openapi            # rewrites docs/api/openapi.json
uv run python -m prospektor.interfaces.api_v2.openapi --check    # exits 1 when the snapshot is stale
cd web && bun run gen:api                                         # regenerates lib/types/openapi.d.ts
```

`bun run check:api` fails when the web types are out of date. The docs site renders the snapshot as
the [API reference](../api/overview.md#reference).

## Migrations

The schema is managed with Alembic. The migrations are in `prospektor/db/migrations/versions/`,
named `<revision>_<slug>.py` with four-digit revision ids (`0015`, then `0016`). The models they must
match are in `prospektor/db/models/`.

To add one:

1. Change the models in `prospektor/db/models/`.
2. Create the file, with the next free revision id:

   ```sh
   uv run alembic revision --rev-id 0016 -m "short description"
   ```

3. Write `upgrade()` and `downgrade()` by hand. Alembic has already set `down_revision` to the current head.
4. Apply it to your local database (as the superuser, so without `PROSPEKTOR_DATABASE_ROLE`):

   ```sh
   uv run prospektor-admin db upgrade
   ```

5. Run the database tests. `tests/test_db_schema.py` checks that the models match the migrated
   schema and that upgrade, downgrade and upgrade again succeed. `tests/test_isolation_db.py` checks
   that every table holding an organisation's rows enforces row-level security.

`prospektor-admin db upgrade` also creates the next months' partitions of `leads` and hands every
table to the `prospektor_admin` role. `prospektor-admin db downgrade <revision>` takes the schema
back; it drops data. In production the `migrate` service runs `db bootstrap` and `db upgrade` on
every deploy. The admin commands are listed in the [CLI reference](../reference/cli.md#prospektor-admin);
every environment variable is in [configuration](../self-hosting/configuration.md).

