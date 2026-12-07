# Nightly Postgres dumps with a restore drill (deploy/backup/pk-backup), run as the `backup` service.
# Build context: the repository root.
#   docker build -f deploy/docker/backup.Dockerfile -t prospektor-backup .
# Connects with the libpq variables (PGHOST, PGUSER, PGDATABASE, PGPASSWORD) as the superuser.

FROM postgres:16

# curl and openssl are used only by the optional off-site upload and the heartbeat ping.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl openssl \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /backups && chown postgres:postgres /backups

COPY --chmod=755 deploy/backup/pk-backup /usr/local/bin/pk-backup

USER postgres
# Unhealthy when no dump has succeeded in the last 26 hours.
HEALTHCHECK --interval=5m --timeout=10s --start-period=5m --retries=2 CMD ["pk-backup", "healthcheck"]
ENTRYPOINT ["pk-backup"]
CMD ["loop"]
