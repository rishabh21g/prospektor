---
title: Releases
description: How commits become versions, what CI checks, and what a release publishes.
---

Releases are automated. Commit messages follow Conventional Commits, release-please turns them into
a version, a changelog entry and a tag, and the release workflow publishes the container images and,
when switched on, the Python package.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/):

```text
<type>(<optional scope>): <summary>

<optional body>

<optional footers>
```

| Type | Use it for | Release |
| --- | --- | --- |
| `feat` | A new capability | Minor bump |
| `fix` | A bug fix | Patch bump |
| `perf` | A performance improvement | Patch bump |
| `docs` | Documentation only | None on its own |
| `refactor` | Code change with no behaviour change | None on its own |
| `test` | Tests only | None on its own |
| `build` | Build system, dependencies, Dockerfiles | None on its own |
| `ci` | GitHub Actions workflows | None on its own |
| `chore` | Anything else | None on its own |

Add a scope when it helps: `fix(crawl): keep the phone number found on the contact page`. Mark a breaking change with
`!` after the type (`feat(api)!: ...`) or a `BREAKING CHANGE:` footer that says what breaks and what
to do. Pull request titles follow the same format, because a squash merge makes the title the commit.

## Versioning

Prospektor uses [Semantic Versioning](https://semver.org/). One version covers the Python package,
the API, the web app and the images.

Before 1.0.0, `bump-minor-pre-major` is on in `release-please-config.json`: a breaking change bumps
the minor version (0.3.0 to 0.4.0), not the major. A `feat` also bumps the minor version, and a `fix`
the patch version. Read a 0.x minor release's changelog before you upgrade.

## How a release happens

release-please runs on every push to `main` (`.github/workflows/release.yml`). Its configuration:

| File | Setting |
| --- | --- |
| `release-please-config.json` | `release-type: python`, `include-v-in-tag: true`, `bump-minor-pre-major: true`, changelog in `CHANGELOG.md` |
| `.release-please-manifest.json` | The current version of the package at the repository root (`"."`) |

1. release-please reads the commits since the last release and keeps one release pull request open.
   It updates the version in `pyproject.toml`, in `web/package.json` (an `extra-files` entry), and in
   `.release-please-manifest.json`, and adds the release's section to `CHANGELOG.md`.
2. A maintainer merges the release pull request.
3. release-please tags the merge commit `vX.Y.Z` and creates the GitHub release.
4. The `images` job builds and pushes three images from that tag, for `linux/amd64` and `linux/arm64`.
5. The `pypi` job publishes the package, if publishing is switched on.

To force a version, add a `Release-As: X.Y.Z` footer to a commit on `main`.

## What a release publishes

### Container images

| Image | Dockerfile | Contents |
| --- | --- | --- |
| `ghcr.io/rishabh21g/prospektor` | `deploy/docker/app.Dockerfile` | The Python app: API, workers, scheduler, migrate, admin CLI |
| `ghcr.io/rishabh21g/prospektor-web` | `deploy/docker/web.Dockerfile` | The web app and docs site |
| `ghcr.io/rishabh21g/prospektor-backup` | `deploy/docker/backup.Dockerfile` | Postgres 16 tools plus the backup job |

For release `v0.2.0` each image gets four tags:

| Tag | Moves? |
| --- | --- |
| `0.2.0` | No |
| `v0.2.0` | No |
| `0.2` | Yes, to the newest patch of 0.2 |
| `latest` | Yes, to the newest release |

The app image is built with `PROSPEKTOR_RELEASE` set to the version. The web image is built with
`NEXT_PUBLIC_HOSTED_URL` from the repository variable of the same name, empty when unset.

Self-hosters choose a release with `PROSPEKTOR_VERSION` in `.env` (default `latest`); pin it to an
exact version such as `0.2.0` in production. See
[upgrades and backups](../self-hosting/upgrades-and-backups.md).

### Python package

The `pypi` job runs only when the repository variable `PUBLISH_PYPI` is `true`. It builds with
`uv build` and publishes with PyPI trusted publishing: PyPI must trust this repository's
`release.yml` workflow in the `pypi` environment. No API token is stored. Until it is switched on,
install from Git:

```sh
uvx --from git+https://github.com/rishabh21g/prospektor prospektor --version
```

## CI

`.github/workflows/ci.yml` runs on every pull request and every push to `main`:

| Job | What it does |
| --- | --- |
| `python` | Python 3.14 with uv: `uv sync --frozen --extra server`, `ruff check prospektor tests`, then `pytest -q` with `postgres:16` and `redis:7` service containers, so the database and Redis tests run too |
| `web` | Node 22 and Bun: `bun install --frozen-lockfile`, then `typecheck`, `lint`, `test` and `build` |
| `images` | Builds the three images without pushing them, to catch a broken Dockerfile |
| `gitleaks` | Scans the full history for committed secrets |

All four run on every pull request. The OpenAPI snapshot check runs inside the Python tests (see
[changing the API](./development.md#changing-the-api)).

Dependabot opens grouped weekly updates for the Python dependencies (uv), the web dependencies
(Bun), GitHub Actions and the Docker base images (`.github/dependabot.yml`).

## The changelog

`CHANGELOG.md` is written by release-please from the commit messages. Do not edit released sections
by hand; a clear commit summary is what makes a clear changelog line. `fix`, `feat` and `perf`
commits and breaking changes appear in it.
