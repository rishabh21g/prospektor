# The web app (Next 16: landing page, dashboard and the docs site). Build context: the repository
# root, because the docs site is rendered from ../docs.
#   docker build -f deploy/docker/web.Dockerfile -t prospektor-web .
# bun installs and runs the build script; Node runs Next, in the build and at run time.

FROM node:22-slim AS base
COPY --from=oven/bun:1.4.2 /usr/local/bin/bun /usr/local/bin/bun
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app/web

FROM base AS build
COPY web/package.json web/bun.lock ./
RUN bun install --frozen-lockfile
COPY docs/ /app/docs/
COPY web/ ./
# NEXT_PUBLIC_* values are compiled into the browser bundle, and `next build` fixes where /api/* is
# forwarded, so all three are build arguments: changing one needs a rebuild.
#   NEXT_PUBLIC_SITE_URL         the canonical public origin, e.g. https://leads.example.com
#   NEXT_PUBLIC_HOSTED_URL       optional: a hosted instance the landing page links to
#   PROSPEKTOR_API_INTERNAL_URL  where the API answers from this container; empty: http://api:8220
ARG NEXT_PUBLIC_SITE_URL
ARG NEXT_PUBLIC_HOSTED_URL
ARG PROSPEKTOR_API_INTERNAL_URL
ENV NEXT_PUBLIC_SITE_URL=$NEXT_PUBLIC_SITE_URL \
    NEXT_PUBLIC_HOSTED_URL=$NEXT_PUBLIC_HOSTED_URL \
    PROSPEKTOR_API_INTERNAL_URL=$PROSPEKTOR_API_INTERNAL_URL
# web/public may be empty, and git does not keep empty directories.
RUN mkdir -p public && bun run build

FROM base AS prod-deps
COPY web/package.json web/bun.lock ./
RUN bun install --frozen-lockfile --production

FROM node:22-slim
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3220 \
    HOSTNAME=0.0.0.0
WORKDIR /app/web
COPY --from=build /app/docs /app/docs
COPY --from=prod-deps /app/web/node_modules ./node_modules
COPY --from=build /app/web/package.json /app/web/next.config.ts ./
COPY --from=build /app/web/public ./public
COPY --from=build /app/web/.next ./.next
RUN rm -rf .next/cache && mkdir .next/cache && chown node:node .next/cache

USER node
EXPOSE 3220
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3220/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "node_modules/next/dist/bin/next", "start", "--port", "3220", "--hostname", "0.0.0.0"]
