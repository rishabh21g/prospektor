#!/bin/sh
# One image, one service per container: PROSPEKTOR_ROLE picks what this container runs.
# A command given to the container runs instead, whatever the role:
#   docker run --rm IMAGE prospektor-admin org list
set -eu

ROLES="api, worker-search, worker-crawl, worker-enrich, scheduler, migrate"

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

case "${PROSPEKTOR_ROLE:-}" in
  api)
    exec prospektor-api-v2
    ;;
  worker-search)
    exec prospektor-worker --queues search --module prospektor.workers.search
    ;;
  worker-crawl)
    exec prospektor-worker --queues crawl --module prospektor.workers.crawl
    ;;
  worker-enrich)
    exec prospektor-worker --queues enrich,sync \
      --module prospektor.workers.enrich \
      --module prospektor.workers.website \
      --module prospektor.workers.exports \
      --module prospektor.integrations.push \
      --module prospektor.integrations.inbound \
      --module prospektor.integrations.pull \
      --module prospektor.workers.source_purge
    ;;
  scheduler)
    exec prospektor-scheduler
    ;;
  migrate)
    # The roles first: a database with no init scripts has none, and `upgrade` logs in as one.
    prospektor-admin db bootstrap
    exec prospektor-admin db upgrade
    ;;
  "")
    echo "entrypoint: set PROSPEKTOR_ROLE to one of: $ROLES (or pass a command)" >&2
    exit 64
    ;;
  *)
    echo "entrypoint: unknown PROSPEKTOR_ROLE '$PROSPEKTOR_ROLE'; expected one of: $ROLES" >&2
    exit 64
    ;;
esac
