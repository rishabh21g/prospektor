---
title: Docker Compose
description: Run the whole stack on one machine with compose.yml, from clone to first admin account.
---

`compose.yml` at the repository root runs everything on one machine: Postgres, Redis, `migrate`, the
API, the three workers, the scheduler, the web app and the backup service. This page takes you from an
empty server to a working instance. If the server is brand new, do [Preparing a VPS](./vps.md) first.

## 1. Get the files

```sh
git clone https://github.com/rishabh21g/prospektor.git
cd prospektor
cp .env.example .env
```

You only need `compose.yml` and `.env` to run the published images; the rest of the checkout is for
building from source.

## 2. Generate the secrets

Nothing has a default secret. `docker compose` refuses to start and names the first variable that is
missing. Generate each value and paste it into `.env`:

```sh
openssl rand -base64 32                  # PROSPEKTOR_SECRET_KEY
echo "k1:$(openssl rand -base64 32)"     # PROSPEKTOR_CREDENTIALS_KEYS
openssl rand -hex 24                     # PROSPEKTOR_POSTGRES_PASSWORD
openssl rand -hex 24                     # PROSPEKTOR_DB_API_PASSWORD
openssl rand -hex 24                     # PROSPEKTOR_DB_WORKER_PASSWORD
openssl rand -hex 24                     # PROSPEKTOR_DB_CRAWL_PASSWORD
openssl rand -hex 24                     # PROSPEKTOR_DB_ADMIN_PASSWORD
openssl rand -hex 24                     # PROSPEKTOR_REDIS_PASSWORD
```

The database and Redis passwords are hex because they go inside connection URLs. Keep a copy of every
value in a password manager. Losing `PROSPEKTOR_CREDENTIALS_KEYS` makes the provider keys and CRM tokens
your users stored unreadable; see [Security](./security.md).

## 3. Set the public origin

```sh
PROSPEKTOR_PUBLIC_ORIGIN=https://leads.example.com
```

This is the site's origin as the browser sees it: scheme and host, no path, no trailing slash. The API
accepts browser writes only from this origin, so sign-in fails when it differs from the address bar.
Links in exports and pushed CRM records point here too.

## 4. Start it

```sh
docker compose up -d
```

This pulls `ghcr.io/rishabh21g/prospektor`, `prospektor-web` and `prospektor-backup` at the tag in
`PROSPEKTOR_VERSION` (`latest` by default). Pin a release in production so an upgrade is a decision,
not a side effect of a restart:

```sh
PROSPEKTOR_VERSION=0.2.0
```

To build the images from your checkout instead:

```sh
docker compose up -d --build
```

A local build compiles `PROSPEKTOR_PUBLIC_ORIGIN` into the web image as its canonical site URL; the
published web image carries none.

### What `migrate` does

Every Python service waits for `migrate` to finish successfully. It runs two steps:

1. `prospektor-admin db bootstrap`, as the Postgres superuser: creates the four login roles
   (`prospektor_api`, `prospektor_worker`, `prospektor_crawl`, `prospektor_admin`) and their grants,
   with the passwords from `PROSPEKTOR_DB_*_PASSWORD`. It skips what already exists.
2. `prospektor-admin db upgrade`, as `prospektor_admin`: migrates the schema to the newest revision and
   creates the upcoming monthly lead partitions.

If either step fails, `migrate` exits non-zero and nothing else starts. Read why with
`docker compose logs migrate`.

Check that everything came up:

```sh
docker compose ps
```

`migrate` shows `exited (0)`; every other service shows `running` or `healthy`.

## 5. Route the site

The browser must reach the web app and the API on one host, over HTTPS:

| Path | Goes to | Notes |
|---|---|---|
| `/api` and everything under it | `api:8220` | Do not strip the path: the API serves `/api/v2` itself. |
| everything else | `web:3220` | |

Only `web` publishes a port, on `127.0.0.1:3220` by default (`PROSPEKTOR_WEB_BIND`,
`PROSPEKTOR_WEB_PORT`). `api` is reachable only on the compose network. Two setups work:

- **A reverse proxy on the compose network** (recommended): it sends `/api` straight to `api:8220` and
  the rest to `web:3220`.
- **A reverse proxy on the host** that sends everything to `127.0.0.1:3220`. The web app then forwards
  `/api` to the API itself. This works, but every API call takes an extra hop, and Next's forward drops
  a live search stream after 30 seconds of silence.

[Preparing a VPS](./vps.md#reverse-proxy-with-caddy) has a Caddy setup for both. The proxy terminates
TLS; the session cookie is never sent over plain HTTP.

## 6. Check it

Health endpoints:

| Endpoint | Means |
|---|---|
| `GET /api/v2/health` | The API process is up. |
| `GET /api/v2/ready` | The API reaches Postgres and Redis; answers `{"status":"ok"}`. |
| `GET /healthz` | The web app is up. |

The scheduler and backup containers have their own health checks built into their images
(`prospektor-scheduler --healthcheck`, `pk-backup healthcheck`). The workers have none: a worker that
exits is restarted, and the scheduler's reconciler re-sends tasks a hung worker held.

Smoke checks once the proxy is in place:

```sh
H=https://leads.example.com
curl -fsS $H/api/v2/ready                              # 200, {"status":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' $H/app        # 307 (redirect to /login)
curl -s -o /dev/null -w '%{http_code}\n' http://leads.example.com/   # a redirect to https
```

Then, in a browser: sign up, run a search with a limit of 5, open a lead, export a CSV, sign out and
sign in again.

## 7. Create the first account and an admin

How people get accounts depends on `PROSPEKTOR_SIGNUP_MODE`:

| Mode | Who can sign up |
|---|---|
| `open` (default) | Anyone. Each new organisation starts with `PROSPEKTOR_SIGNUP_CREDITS` credits (500). |
| `invite_only` | Only someone holding an invitation link. |
| `closed` | Nobody, invitations included. |

There is no mail provider: `PROSPEKTOR_EMAIL_MODE` is `off`, and password resets and invitations are
links an operator prints and hands over. Operator commands run in the `scheduler` container, whose
database login (`prospektor_admin`) can work across organisations:

```sh
docker compose exec scheduler prospektor-admin --help
```

The commands that print a link build it from `PROSPEKTOR_PUBLIC_ORIGIN`, which the `scheduler`
container does not have. Pass it with `-e`, or the link starts with `http://localhost:3220`:

```sh
docker compose exec -e PROSPEKTOR_PUBLIC_ORIGIN=https://leads.example.com scheduler prospektor-admin user reset-link you@example.com
```

| Command | Does |
|---|---|
| `org list` | Lists organisations with their balance and member count. |
| `org create <name>` | Creates an empty organisation. |
| `org invite <org> <email> [--role owner\|admin\|member]` | Prints a one-time invitation link (`owner` by default). |
| `user list` | Lists users and whether each is verified or disabled. |
| `user reset-link <email>` | Prints a one-time password-reset link, valid one hour. |
| `user disable <email>` | Blocks sign-in and ends the user's sessions. |
| `credits grant <org> <amount> [--reason …]` | Adds credits. `<org>` is an id, a name or a member's email. |
| `key create <org> [--label …] [--scopes read,write,enrich]` | Creates an API key and prints it once. |
| `key list <org>`, `key revoke …` | Lists or revokes API keys. |
| `search status <id>`, `search cancel <id>` | Inspects or cancels a search. |

### With open signup

1. Open `https://leads.example.com/signup` and create your account.
2. Verify the address. Without email, a reset link does it: using it marks the address verified.

   ```sh
   docker compose exec -e PROSPEKTOR_PUBLIC_ORIGIN=https://leads.example.com \
     scheduler prospektor-admin user reset-link you@example.com
   ```

   Open the link and set your password again.

3. Make yourself a platform admin. Add your address to `.env` and recreate the API:

   ```sh
   PROSPEKTOR_PLATFORM_ADMINS=you@example.com
   ```

   ```sh
   docker compose up -d api
   ```

   Only verified addresses count; the dashboard then shows the Admin section.

### With invite-only signup

```sh
docker compose exec scheduler prospektor-admin org create "Acme"
docker compose exec -e PROSPEKTOR_PUBLIC_ORIGIN=https://leads.example.com \
  scheduler prospektor-admin org invite Acme you@example.com
docker compose exec scheduler prospektor-admin credits grant Acme 1000 --reason "starting balance"
```

Open the printed link and sign up with that address. An organisation made with `org create` starts with
no credits, hence the grant. A link copied by an operator does not verify the address, so use
`user reset-link` as above before adding yourself to `PROSPEKTOR_PLATFORM_ADMINS`.

If you do not want to charge credits at all, set every `PROSPEKTOR_CREDITS_PER_*` variable to `0`
([Configuration](./configuration.md#credits)).

## 8. Turn on features

Search options are offered only when listed in `PROSPEKTOR_FEATURES` and their provider keys are set:

| Feature | Needs |
|---|---|
| `scoring` | An AI provider for model scores (`PROSPEKTOR_ANTHROPIC_API_KEY`, `PROSPEKTOR_OPENAI_API_KEY` or `PROSPEKTOR_AI_BASE_URL`); without one, scores are rule-based. |
| `verification` | At least one verifier key, for example `PROSPEKTOR_MILLIONVERIFIER_API_KEY`. |
| `email_finding` | At least one finder key, for example `PROSPEKTOR_HUNTER_API_KEY`. |

```sh
PROSPEKTOR_FEATURES=scoring,verification,email_finding
```

Then `docker compose up -d`: compose recreates only the services whose configuration changed. The
providers and their variables are in [Providers](../providers/index.md); the model settings are in
[AI](../ai/index.md).

## Logs

```sh
docker compose logs -f api
docker compose logs -f worker-search worker-crawl worker-enrich
docker compose logs --since 1h scheduler
```

Each container's log is rotated at 10 MB, five files kept. `PROSPEKTOR_LOG_LEVEL` (default `INFO`)
sets the Python services' level.

## Stop and start

```sh
docker compose stop        # stop everything, keep the containers
docker compose start
docker compose down        # remove the containers; the volumes and your data stay
```

`docker compose down -v` also deletes the volumes: the database, the queue, the export files and the
local backups. Do not run it on a server you care about.

Workers stop gracefully. On SIGTERM a worker stops taking tasks and gives running ones
`PROSPEKTOR_WORKER_GRACE_S` (30) seconds. Whatever is unfinished is picked up again after the restart,
so a redeploy does not fail a running search.

## Development

`compose.local.yml` is for development only: it publishes Postgres, Redis and the API on localhost and
serves the site over plain HTTP with a `pk_session` cookie. Never deploy it. See
[Development](../contributing/development.md).
