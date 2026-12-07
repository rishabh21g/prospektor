# Prospektor: guide for coding agents

Prospektor turns a region and a business category into a deduplicated list of local businesses with
website, phone and email, and where each value came from. It ships as a CLI and an MCP server (local,
no account, no database) and as a hosted stack: a FastAPI API under `/api/v2`, Taskiq workers on
Redis, Postgres, and a Next.js web app. Licence: AGPL-3.0.

Architecture: [docs/architecture/overview.md](docs/architecture/overview.md). Configuration:
[docs/self-hosting/configuration.md](docs/self-hosting/configuration.md). Contributor setup:
[docs/contributing/development.md](docs/contributing/development.md).

## Layout

- `prospektor/`: the Python package.
  - `core/`: Pydantic models, the local pipeline, `identity/` (accounts), `credits/` (the ledger), suppression, keys, pure helpers.
  - `discovery/`: geocoding, Overture places, categories. `lake/`: the places lake. `resolution/`: entity resolution. `taxonomy/`: categories.
  - `crawl/`: the three-tier fetcher, robots, SSRF guard, extraction. `websearch/`: finding a missing website.
  - `sources/`: discovery connectors, email finders, credentials. `verify/`: email verifiers.
  - `ai/`: the model client (Anthropic or OpenAI-compatible), ICP scoring, drafts and the send gate.
  - `pipeline/` (the search in stages), `workers/`, `tasks/` (queues), `storage/` (SQL), `db/` (models, migrations, roles).
  - `integrations/`: push targets (HubSpot, Apollo, Clay, webhook).
  - `interfaces/api_v2/` (FastAPI), `interfaces/mcp_server.py`, `cli.py`, `admin_cli.py`.
- `tests/`: flat `test_*.py`. `tests/api_v2_contract.py` is the access contract of every API route.
- `web/`: Next 16 app (landing page, dashboard, docs site at `/docs`), bun, Tailwind 4.
- `docs/`: the documentation, rendered by the web app. `docs/api/openapi.json` is generated.
- `deploy/`: Dockerfiles, entrypoint, per-service env examples, the backup tool.
- `compose.yml`: the whole stack; `compose.local.yml`: local development overrides.
- `skills/prospektor/SKILL.md`, `.claude-plugin/`, `.mcp.json`: the repo is a Claude Code plugin that
  bundles the MCP server and the product skill. The skill is for Prospektor's users, not for you.

## Commands

```sh
uv sync                              # Python 3.14; the dev group includes the `server` extra
uv sync --extra browser              # adds the Playwright fetch tier
uv run pytest -q                     # tests that need Postgres or Redis skip without their URLs
uv run ruff check prospektor tests
uv run prospektor --help             # CLI: search, suppress
uv run prospektor-mcp                # MCP server on stdio
uv run prospektor-api-v2             # API (needs Postgres and Redis)
uv run prospektor-worker --help
uv run prospektor-admin --help       # needs PROSPEKTOR_DATABASE_URL
uv run python -m prospektor.interfaces.api_v2.openapi   # regenerate docs/api/openapi.json

cd web && bun install
bun run dev                          # http://localhost:3220; bun run dev:mock needs no backend
bun run typecheck && bun run lint && bun run test && bun run build
```

Postgres and Redis tests: `docker compose -f compose.yml -f compose.local.yml up -d postgres redis`,
then set `PROSPEKTOR_TEST_DATABASE_URL` and `PROSPEKTOR_TEST_REDIS_URL` (see `compose.local.yml`).

## Rules

- The code is the source of truth. Change the docs in the same change as the behaviour,
  configuration or API they describe.
- Tests never touch the network: `httpx.MockTransport`, `tmp_path` as the data directory,
  `monkeypatch`, and fakes. Every behaviour change comes with a test.
- Data crossing a boundary (HTTP, the queue, the database, a provider) is a Pydantic model
  (`prospektor/core/models.py` is the pattern). Pure helpers stay pure; I/O lives at the edges.
- Environment variables are prefixed `PROSPEKTOR_`. Provider keys accept the unprefixed name as a
  fallback (`PROSPEKTOR_HUNTER_API_KEY`, then `HUNTER_API_KEY`; see `prospektor/core/keys.py`).
- The base install serves the CLI and the MCP server. Server dependencies (FastAPI, SQLAlchemy,
  Taskiq, Redis, psycopg…) live in the `server` extra: code the CLI or MCP server imports must not
  import them (`tests/test_minimal_install.py`).
- A new or changed API route updates `tests/api_v2_contract.py` and the OpenAPI snapshot.
- Small modules with one responsibility, small functions, names that explain. Comments are one or
  two lines and state intent; no banners, no narration of changes.
- Commits follow Conventional Commits (`feat:`, `fix:`, `docs:`…); release-please builds the
  changelog and releases from them.

## Web UI

- Read `web/AGENTS.md` first: Next 16 has breaking changes; trust `web/node_modules/next/dist/docs/`,
  not memory.
- Components come only from Wensity, Magic UI, opensourceui.in, ReUI and Vengeance UI, on a shadcn
  base. MapLibre is allowed for the map canvas only. Headless libraries (TanStack Query or Table) are
  not UI kits and are fine.
- Add from `web/`: `bunx --bun shadcn@latest add @wensity/<name>` (also `@magicui`, `@reui`,
  `@vengeance`). opensourceui.in components are copied by hand into `web/components/osui/`.
- Back up `web/styles/theme.css` before any shadcn add and restore it afterwards: the CLI rewrites it.
- Never run `wensity init`: it rewrites the token layer in `web/styles/tokens.css`.
- Registry components import `motion/react`, not `framer-motion`; do not hand-edit them otherwise.
- Style with the semantic tokens (`bg-surface-1`, `text-text-1`), not raw theme variables.

## Agent setup

`.claude/settings.json` offers the superpowers plugin marketplace. The MCP server in `.mcp.json` runs
from GitHub through `uvx`; for local changes run `uv run prospektor-mcp` instead.

## Cautions

- Never commit `.env` files, API keys or exported lead data. Do not print key files.
- `~/.prospektor` (or `$PROSPEKTOR_HOME`) is the CLI's data directory with the user's suppression
  list. Do not delete it or point tests at it.
- Stop a server you started by its process ID (`kill <pid>`), never by port.
- Run long-lived servers in the background and stop them when done.
