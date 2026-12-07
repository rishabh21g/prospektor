# Contributing

Thanks for helping. Bug reports, fixes and focused features are all welcome. For anything larger
than a small fix, open an issue first so we can agree on the approach before you write the code.

## Development setup

You need [uv](https://docs.astral.sh/uv/), the Python version in `pyproject.toml`, and, for the
web app, [Bun](https://bun.sh/). Docker is needed only for the Postgres and Redis tests.

```sh
uv sync                    # add --extra browser for the Playwright fetch tier
uv run pytest -q           # the suite; tests that need Postgres or Redis skip by default
uv run ruff check prospektor tests
```

The tests that need Postgres and Redis run when two variables are set. The local compose override
publishes both on localhost:

```sh
cp .env.example .env
docker compose -f compose.yml -f compose.local.yml up -d postgres redis
export PROSPEKTOR_TEST_DATABASE_URL=postgresql+psycopg://prospektor:dev@127.0.0.1:5492/prospektor
export PROSPEKTOR_TEST_REDIS_URL=redis://:dev@127.0.0.1:6392/15
uv run pytest -q
```

The Postgres fixtures create a scratch database per session and drop it afterwards, so they never
touch the database the URL names.

Web app:

```sh
cd web
bun install
bun run dev                # http://localhost:3220
bun run typecheck && bun run lint
```

## Conventions

- Tests never touch the network. Use `httpx.MockTransport`, `tmp_path` as the data directory,
  `monkeypatch`, and the fakes in `tests/`. A test that needs a network call is a test that needs a fake.
- Data crossing a boundary (HTTP, the queue, the database, a provider) is a Pydantic model.
- Pure helpers stay pure; I/O lives at the edges (fetching, DNS, provider clients, storage).
- Small modules with one responsibility. Comments say why, in a line or two; no banners.
- Environment variables are prefixed `PROSPEKTOR_`.
- Every behaviour change comes with a test. A bug fix starts with a test that fails without it.

## Commits and pull requests

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/): releases and
`CHANGELOG.md` are generated from them by release-please. Use `feat:`, `fix:`, `docs:`, `refactor:`,
`test:`, `perf:`, `build:`, `ci:` or `chore:`, with a scope when it helps (`fix(crawl): ...`), and
mark breaking changes with `!` or a `BREAKING CHANGE:` footer.

Before you open a pull request:

- [ ] `uv run pytest -q` passes, including the Postgres and Redis tests if you touched storage, workers or the API.
- [ ] `uv run ruff check prospektor tests` passes.
- [ ] For web changes, `bun run typecheck` and `bun run lint` pass.
- [ ] For API changes, the OpenAPI snapshot is regenerated (`uv run python -m prospektor.interfaces.api_v2.openapi`).
- [ ] Docs are updated when behaviour, configuration or the API changes.
- [ ] No secrets, real business contact data or local paths in the diff.

Keep a pull request to one concern; several small ones review faster than one large one.

## Architecture

Start with [`docs/architecture/overview.md`](docs/architecture/overview.md) for the services and the
pipeline, and [`docs/contributing/development.md`](docs/contributing/development.md) for running the
stack locally. [`docs/contributing/adding-a-provider.md`](docs/contributing/adding-a-provider.md) shows
how to add an email finder, a verifier, a source or a push target.

## Licence

By contributing you agree that your contributions are licensed under the
[GNU Affero General Public License v3.0 or later](LICENSE).
