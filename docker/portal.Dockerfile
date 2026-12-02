# knot-shore-portal.
#
# Long-running Next.js dashboard, built and served through the standalone
# output target. The image is built in online mode: the data pages are
# cached and read from the API at API_BASE_URL, which compose sets for
# the running container, and POST /api/revalidate (enabled by
# REVALIDATE_SECRET) clears them after a load.
#
# Node 22 and pnpm 9 match the portal's engines field and CI. Fonts and
# Mermaid are bundled packages, so the build needs no network beyond the
# package registry.

FROM node:22-alpine AS base
ENV PNPM_HOME=/pnpm
ENV PATH=$PNPM_HOME:$PATH
RUN corepack enable && corepack prepare pnpm@9.15.9 --activate

# --- dependencies --------------------------------------------------------
FROM base AS deps
WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

# --- build ---------------------------------------------------------------
FROM base AS builder
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
# Online mode makes the data pages read the API. No API is reachable
# while building, so the pages prerendered here fall back to the
# portal's fixtures with a five-minute lifetime (the home page keeps its
# fallback until the first revalidation; the daily rehearsal revalidates
# once it has loaded).
ENV API_MODE=online
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN pnpm build

# --- runtime -------------------------------------------------------------
FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
RUN addgroup --system --gid 1001 nodejs \
 && adduser --system --uid 1001 nextjs

# The standalone build emits a self-contained server bundle; static
# assets are not traced into it and must be copied alongside.
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs
EXPOSE 3000

# Probe the IPv4 loopback: the server binds 0.0.0.0 and busybox wget
# resolves "localhost" to ::1 without falling back to IPv4. compose.yml
# sets the same check so the platform's healthchecks sit in one file.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
  CMD wget -q -O /dev/null "http://127.0.0.1:${PORT:-3000}/api/health" || exit 1

CMD ["node", "server.js"]
