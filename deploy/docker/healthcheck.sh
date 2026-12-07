#!/bin/sh
# The image's HEALTHCHECK, by PROSPEKTOR_ROLE, so a container is checked however it is deployed.
set -eu

case "${PROSPEKTOR_ROLE:-}" in
  api)
    exec python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/v2/ready' % os.environ.get('PROSPEKTOR_API_PORT', '8220'), timeout=4)"
    ;;
  scheduler)
    exec prospektor-scheduler --healthcheck
    ;;
  *)
    # The workers have no probe yet: one that exits is restarted, one that hangs is caught by the
    # scheduler's reconciler. `migrate` and one-off commands exit on their own.
    exit 0
    ;;
esac
