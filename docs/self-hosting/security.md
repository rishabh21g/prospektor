---
title: Security
description: Secrets and key rotation, database roles, cookies and CSRF, the SSRF guard and container hardening for a self-hosted instance.
---

A Prospektor instance holds account data, the provider keys your users store and the leads they
collect. This page covers what protects them and what you, as the operator, have to do.

## Secrets

| Secret | Generate | Read by | If lost |
|---|---|---|---|
| `PROSPEKTOR_SECRET_KEY` | `openssl rand -base64 32` | api | Replace it. Open download links, pagination cursors and CSRF tokens stop working; browsers may need to reload or sign in again. |
| `PROSPEKTOR_CREDENTIALS_KEYS` | `echo "k1:$(openssl rand -base64 32)"` | api, worker-search, worker-enrich | Stored provider keys and CRM tokens become unreadable. Organisations must enter their keys and reconnect their integrations. |
| `PROSPEKTOR_POSTGRES_PASSWORD`, `PROSPEKTOR_DB_*_PASSWORD`, `PROSPEKTOR_REDIS_PASSWORD` | `openssl rand -hex 24` | see [Configuration](./configuration.md#database-and-redis) | Set new ones; `prospektor-admin db bootstrap --reset-passwords` applies the role passwords. |
| `PROSPEKTOR_BACKUP_ENCRYPTION_KEY` | `openssl rand -base64 32` | backup | Off-site dumps already uploaded cannot be decrypted. |
| Provider keys, OAuth client secrets | from each vendor | see [Configuration](./configuration.md) | Revoke at the vendor and issue new ones. |

Keep every value in a password manager, off the server. On the server, keep `.env` readable by its
owner only (`chmod 600 .env`) and never commit it. Nothing in `compose.yml` has a default secret: a
missing one stops `docker compose` with a message naming it.

The workers and the scheduler keep the HTTP client's request logging at `WARNING`. Some verifiers take
their key in the query string, and a customer's webhook URL is itself a secret, so request URLs never
reach the logs.

## The credentials key ring

Provider keys and OAuth tokens that organisations store are encrypted with AES-256-GCM before they
reach the database. Each stored value is bound to its row, so a ciphertext copied to another row does
not decrypt.

`PROSPEKTOR_CREDENTIALS_KEYS` is a comma-separated ring of `<id>:<base64 of exactly 32 bytes>`:

```sh
PROSPEKTOR_CREDENTIALS_KEYS=k2:<new key>,k1:<old key>
```

The first key encrypts every new value. Every key in the ring decrypts. Each stored value records the
id of the key that encrypted it. The API refuses to start if the ring is empty, an id repeats, or a key
is not 32 bytes. Set the same ring on `api`, `worker-search` and `worker-enrich`.

### Rotating the key

1. Generate a new key and put it first, keeping the old one:

   ```sh
   echo "k2:$(openssl rand -base64 32)"
   ```

   ```sh
   PROSPEKTOR_CREDENTIALS_KEYS=k2:<new key>,k1:<old key>
   ```

2. Restart the three services that read it: `docker compose up -d api worker-search worker-enrich`.

From then on, new values are encrypted with `k2`. There is no bulk re-encrypt command: an existing
value is re-encrypted only when it is written again, when an organisation saves its key again,
reconnects an integration, or an OAuth token is refreshed. So the old key must stay in the ring as long
as any row still uses it. Check with:

```sh
docker compose exec postgres psql -U prospektor -d prospektor -c \
  "SELECT credentials_key_id, count(*) FROM connections WHERE credentials_enc IS NOT NULL GROUP BY 1"
```

Remove `k1` only when no row lists it. If the old key leaked, ask the affected organisations to rotate
the keys they stored at their vendors and save the new ones.

## Database roles and row-level security

Each service logs in to Postgres as its own role, created by `migrate`:

| Role | Used by | Can |
|---|---|---|
| `prospektor_api` | api | Read and write tenant tables, row-level security enforced. |
| `prospektor_worker` | worker-search, worker-enrich | The same, row-level security enforced. |
| `prospektor_crawl` | worker-crawl | No tenant table at all: the service that fetches arbitrary websites never sees customer data. |
| `prospektor_admin` | scheduler, migrate, `prospektor-admin` | Owns the schema and bypasses row-level security: its jobs span organisations. |

Tenant tables carry an `org_id`, and row-level security policies limit every query to the organisation
the transaction is scoped to. A bug in a query therefore cannot return another organisation's rows to
the API or the workers. The superuser login (`prospektor`) is used only by `migrate`'s bootstrap step and
the backup service. See [Data model](../architecture/data-model.md) for the tables and policies.

Postgres and Redis are not published to the host; only containers on the compose network reach them.

## Sessions, cookies and CSRF

Browsers sign in with an email and password and get a session cookie, `__Host-pk_session`: HttpOnly,
Secure, `SameSite=Lax`, `Path=/`, no `Domain`. The `__Host-` prefix means a browser only accepts it over
HTTPS and only sends it to the exact host that set it. So:

- Serve the site over HTTPS only, on one host, with `/api` routed to the API on that same host.
- Set `PROSPEKTOR_PUBLIC_ORIGIN` to exactly what the address bar shows.
- `PROSPEKTOR_SESSION_COOKIE_NAME` must be the same on `api` and `web`.

For plain-HTTP development only: `PROSPEKTOR_COOKIE_SECURE=false` with `PROSPEKTOR_ENV=dev`, and the
cookie becomes `pk_session`. The API refuses `PROSPEKTOR_COOKIE_SECURE=false` in any other environment,
and refuses a `__Host-` name without `Secure`. `compose.local.yml` sets this up.

Every write made with the session cookie must pass three checks, or it is refused with
`403 csrf_failed`:

1. The `Origin` header equals `PROSPEKTOR_PUBLIC_ORIGIN` (or, without one, `Sec-Fetch-Site: same-origin`).
2. The body is `application/json` (or `multipart/form-data` for uploads).
3. The `X-CSRF-Token` header carries the session's token, which the dashboard reads from the `pk_csrf`
   cookie.

Requests with an API key skip these checks, since a browser never sends a key on its own.

Sessions end after `PROSPEKTOR_SESSION_IDLE_DAYS` (14) unused or `PROSPEKTOR_SESSION_ABSOLUTE_DAYS` (30)
in all, and the session id rotates every `PROSPEKTOR_SESSION_ROTATE_HOURS` (24). Disabling a user
(`prospektor-admin user disable`) or resetting a password ends every session of that user.

## Passwords

Passwords are hashed with Argon2id: 19 MiB of memory (`PROSPEKTOR_ARGON2_MEMORY_KIB=19456`), 2 iterations
(`PROSPEKTOR_ARGON2_TIME_COST`), 1 lane (`PROSPEKTOR_ARGON2_PARALLELISM`). At most
`PROSPEKTOR_ARGON2_CONCURRENCY` (4) hashes run at once per API process, so a burst of sign-ins cannot
exhaust memory; a request that waits more than `PROSPEKTOR_ARGON2_WAIT_SECONDS` (5) for a slot is refused
as busy. Sign-in attempts are throttled per client address, repeated failures lock the account for a
while, and a sign-in with an unknown email takes as long as one with a wrong password.

## Client addresses and proxies

Rate limits and audit records use the client's address. The API believes `X-Forwarded-For` only when the
request comes from a network in `PROSPEKTOR_TRUSTED_PROXIES` (by default the private ranges Docker
uses: `10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`). If your proxy reaches the API from elsewhere, add its
network. Do not add public ranges: anyone there could then choose the address they are counted as.

## The SSRF guard

The crawler fetches websites named by third-party data, and webhook pushes post to URLs your users
type. Both go through one guard (`prospektor/crawl/ssrf.py`) before any connection is made:

- The host must be a public name. IP literals, single-label names (`localhost`, compose service names)
  and `.internal`, `.local`, `.localhost` suffixes are refused.
- Every address the name resolves to must be globally routable: private, loopback, link-local and
  carrier-grade NAT ranges are refused, including IPv4 addresses hidden in IPv6 forms. The connection
  goes to the address that was checked, not to a second DNS answer.
- Crawls use ports 80, 443, 8080 and 8443 only and re-check every redirect. Webhooks use HTTPS on port
  443 only and follow no redirects.
- `PROSPEKTOR_OWN_ADDRESSES` lists this server's own public addresses so the crawler cannot be pointed
  back at it. Set it on `worker-crawl` and `worker-enrich`.

## Container hardening

`compose.yml` runs the Python services, `web` and `backup` with all Linux capabilities dropped
(`cap_drop: [ALL]`) and `no-new-privileges`. The Python image runs as uid 10001, the web image as the
`node` user and the backup image as `postgres`; none runs as root. Every container has a memory limit.
Only `web` publishes a port, on `127.0.0.1` by default. The web app sends `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff` and a `frame-ancestors 'none'` content security policy.

## Suppression and data protection

Each organisation keeps a suppression list of email addresses and domains (Settings, Suppression
in the dashboard, or the API). Suppressed entries are left out of searches, single-company enrichment and
exports. Self-hosting does not change your obligations: you are the operator of the data you collect.

## Reporting a vulnerability

Do not open a public issue. Follow [SECURITY.md](https://github.com/rishabh21g/prospektor/blob/main/SECURITY.md).
