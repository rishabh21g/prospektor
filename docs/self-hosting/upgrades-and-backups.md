---
title: Upgrades and backups
description: Release tags, upgrading and rolling back, the backup service, the restore drill and a full restore.
---

This page covers keeping an instance current and recoverable. Commands assume the
[Docker Compose](./docker-compose.md) install; on [Dokploy](./dokploy.md) run the same commands in each
application's terminal.

## Releases and image tags

Every release publishes the three images, for `linux/amd64` and `linux/arm64`, with four tags:

| Tag | Example | Moves? |
|---|---|---|
| `X.Y.Z` | `0.2.0` | Never. |
| `vX.Y.Z` | `v0.2.0` | Never. Same image as `X.Y.Z`. |
| `X.Y` | `0.2` | To the newest patch release of that minor version. |
| `latest` | `latest` | To the newest release. |

`PROSPEKTOR_VERSION` picks the tag for all three images. Pin an exact version in production:

```sh
PROSPEKTOR_VERSION=0.2.0
```

With `latest`, any `docker compose pull` can upgrade you, schema migration included.

What changed in each release, and anything you must do by hand, is in
[`CHANGELOG.md`](https://github.com/rishabh21g/prospektor/blob/main/CHANGELOG.md). Versions follow semantic versioning: read every entry between
your version and the new one before you upgrade, and look for breaking changes in particular.

## Upgrade

1. Read the changelog entries between your version and the target.
2. Take a fresh dump:

   ```sh
   docker compose exec backup pk-backup now
   ```

3. Set the new version in `.env`:

   ```sh
   PROSPEKTOR_VERSION=0.3.0
   ```

4. Pull and restart:

   ```sh
   docker compose pull
   docker compose up -d
   ```

`migrate` runs first and migrates the schema. Every other Python service waits for it to exit
successfully. If it fails, the rest are not recreated, and the running containers stay on the previous
version: read `docker compose logs migrate`, fix the cause, and run `docker compose up -d` again.

Workers finish or hand back their running tasks on shutdown, and the new containers pick them up, so
searches in progress survive an upgrade. HTTP requests can see a gap of a few seconds while `api`
restarts; live search streams reconnect and resume where they left off.

Then check `curl -fsS https://leads.example.com/api/v2/ready` and open the dashboard.

## Roll back

Migrations run forward. An older image cannot start on a schema newer than it knows: its `migrate`
fails with an unknown revision, and nothing else starts. To go back a version you have two choices.

**Restore the dump you took before upgrading** (simplest, loses what changed since):
set `PROSPEKTOR_VERSION` back, then follow [Restore](#restore) with that dump.

**Downgrade the schema with the newer image, then switch** (keeps data, but a downgrade can drop
columns or tables the newer version added). Find the revision the older version ran:

```sh
docker compose exec postgres psql -U prospektor -d prospektor -c 'SELECT version_num FROM alembic_version'
```

Note it before you upgrade. To go back, while the newer version is still installed:

```sh
docker compose stop api web worker-search worker-crawl worker-enrich scheduler
docker compose run --rm migrate prospektor-admin db downgrade <revision>
```

Then set `PROSPEKTOR_VERSION` to the older release and run `docker compose up -d`. A downgrade is a
manual action: read the migration you are undoing first.

## Backups

The `backup` service (`ghcr.io/rishabh21g/prospektor-backup`) runs `pk-backup loop`:

- A `pg_dump --format=custom` when it first starts with no dump on the volume, then every day at
  `PROSPEKTOR_BACKUP_SCHEDULE` (`02:00` UTC).
- Each dump is checked with `pg_restore --list` before it counts; a dump that cannot be listed is not
  kept.
- Dumps live in `/backups/dumps` on the `backups` volume, named `prospektor-<UTC timestamp>.dump`, and
  are deleted after `PROSPEKTOR_BACKUP_KEEP_DAYS` (14) days.
- After each successful dump it fetches `PROSPEKTOR_BACKUP_HEARTBEAT_URL`, if set. Point it at a
  dead-man check (any cron-monitoring service) so you hear about a silent failure.
- The container's health check fails when no dump has succeeded in the last 26 hours.

Commands, run inside the container:

| Command | Does |
|---|---|
| `pk-backup now` | One dump now, then retention and the off-site copy. |
| `pk-backup list` | Lists the dumps on the volume. |
| `pk-backup drill [dump]` | Restores the newest dump (or the one given) into a scratch database, checks it, drops it. |
| `pk-backup healthcheck` | Exits 0 if a dump succeeded in the last 26 hours. |

```sh
docker compose exec backup pk-backup list
```

### Off-site copy

The `backups` volume is on the same machine as the database. It protects you from a bad migration or a
mistaken delete, not from losing the server. For that, set all six variables (or none):

```sh
PROSPEKTOR_BACKUP_S3_ENDPOINT_URL=https://s3.example.com
PROSPEKTOR_BACKUP_S3_BUCKET=prospektor-backups
PROSPEKTOR_BACKUP_S3_REGION=auto
PROSPEKTOR_BACKUP_S3_ACCESS_KEY_ID=...
PROSPEKTOR_BACKUP_S3_SECRET_ACCESS_KEY=...
PROSPEKTOR_BACKUP_ENCRYPTION_KEY=...      # openssl rand -base64 32
```

Any S3-compatible bucket works. Each dump is encrypted with `PROSPEKTOR_BACKUP_ENCRYPTION_KEY`
(AES-256-CBC, PBKDF2) before upload and stored as `dumps/YYYY/MM/DD/<name>.dump.enc`, so the provider
only holds ciphertext. Without the encryption key nothing is uploaded, and without a copy of it the
uploads cannot be read: keep it in your password manager, not only on the server. A failed upload is
logged, the dump stays on the volume, and the heartbeat is not sent.

Prove the off-site copy once by downloading a file and restoring it (see [Restore](#restore)).

### What is not backed up

| Not in the dump | Why, and what to do |
|---|---|
| Secrets (`.env`: `PROSPEKTOR_SECRET_KEY`, `PROSPEKTOR_CREDENTIALS_KEYS`, passwords, the backup encryption key) | Keep them in a password manager. Without `PROSPEKTOR_CREDENTIALS_KEYS` the stored provider keys and CRM tokens in a restored database are unreadable. |
| Redis | Rebuilt from Postgres: the scheduler re-sends unfinished tasks. |
| Export files (`objects` volume) | Short-lived; users can export again. |
| The places lake (`lake-cache` volume) | Rebuilt by the next ingest. |

## The restore drill

A backup you have never restored is a hope. Run the drill once after the first deploy, then monthly:

```sh
docker compose exec backup pk-backup now
docker compose exec backup pk-backup drill
```

The drill restores the newest dump into a scratch database (`prospektor_drill`) on the same Postgres
server, then checks it:

- the schema revision matches the live database's;
- the row counts of `orgs`, `users`, `api_keys`, `credit_ledger`, `leads` and `suppression_entries` are
  plausible against the live ones;
- row-level security is on for `searches`, `leads` and `lead_contacts`;
- every organisation's credit balance equals the sum of its ledger.

It drops the scratch database and prints `drill: PASSED`, or `drill: FAILED` and exits 1. It needs free
disk equal to the size of the database.

## Restore

This replaces the live database with a dump. Anything written after the dump is lost, including
suppression entries added since; note those first if the old database is still readable.

1. See which dumps you have, and take one of the current state in case you need to go back:

   ```sh
   docker compose exec backup pk-backup list
   docker compose exec backup pk-backup now
   ```

   To restore an off-site copy instead, download it, decrypt it, and copy it onto the volume:

   ```sh
   openssl enc -d -aes-256-cbc -pbkdf2 -pass env:PROSPEKTOR_BACKUP_ENCRYPTION_KEY \
     -in prospektor-<stamp>.dump.enc -out prospektor-<stamp>.dump
   docker compose cp prospektor-<stamp>.dump backup:/backups/dumps/
   ```

2. Stop everything that writes to the database:

   ```sh
   docker compose stop api web worker-search worker-crawl worker-enrich scheduler
   ```

3. Drop and recreate the database:

   ```sh
   docker compose exec backup dropdb --force prospektor
   docker compose exec backup createdb prospektor
   ```

4. Recreate the roles and their grants on the new database:

   ```sh
   docker compose run --rm migrate prospektor-admin db bootstrap
   ```

5. Restore the dump:

   ```sh
   docker compose exec backup pg_restore --exit-on-error --dbname prospektor /backups/dumps/prospektor-<stamp>.dump
   ```

6. Start everything again. `migrate` runs first and brings the schema up to the running version:

   ```sh
   docker compose up -d
   ```

7. Check `GET /api/v2/ready`, sign in, and run `pk-backup drill` against the restored database.
