# The Python image: the API, the workers, the scheduler and `migrate`, one per container.
# PROSPEKTOR_ROLE picks the service (deploy/docker/entrypoint.sh). Build context: the repository root.
#   docker build -f deploy/docker/app.Dockerfile -t prospektor .
#   docker run --rm -e PROSPEKTOR_ROLE=api ... prospektor
# State lives in Postgres, Redis and the mounted volumes: /data/objects (export files) and /cache (places lake).

FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.31 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
# The optional dependency groups to install; add `--extra browser` for the Playwright crawl tier.
ARG UV_EXTRAS="--extra server"
WORKDIR /app

# Dependencies first, so a code-only change reuses this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project $UV_EXTRAS

# The project's metadata names README.md and LICENSE: hatchling refuses to build without the readme.
COPY README.md LICENSE ./
COPY prospektor ./prospektor
RUN uv sync --frozen --no-dev --no-editable $UV_EXTRAS


FROM python:3.14-slim
ARG PROSPEKTOR_RELEASE=dev
# Fixed uid/gid. /cache (lake cache), /scratch (ingest) and /data/objects (export files) are mount
# points for named volumes, which inherit this ownership when first created.
RUN groupadd --gid 10001 prospektor \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin prospektor \
 && mkdir -p /cache /scratch /data/objects && chown 10001:10001 /cache /scratch /data/objects

COPY --from=build /app/.venv /app/.venv
COPY --chmod=755 deploy/docker/entrypoint.sh /usr/local/bin/prospektor-entrypoint
COPY --chmod=755 deploy/docker/healthcheck.sh /usr/local/bin/prospektor-healthcheck

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PROSPEKTOR_RELEASE=$PROSPEKTOR_RELEASE \
    PROSPEKTOR_API_HOST=0.0.0.0 \
    PROSPEKTOR_API_PORT=8220 \
    PROSPEKTOR_OBJECT_STORE_DIR=/data/objects \
    PROSPEKTOR_LAKE_CACHE_DIR=/cache/lake

USER 10001:10001
WORKDIR /home/prospektor
EXPOSE 8220
# Timed for the slowest role: the scheduler's check imports the scheduler, about 11 s on half a CPU.
HEALTHCHECK --interval=30s --timeout=20s --start-period=30s --retries=3 CMD ["prospektor-healthcheck"]
ENTRYPOINT ["prospektor-entrypoint"]
