# 0004. Two modes for the portal: bundled fixtures and cached pages from the API

## Context

I wanted a public site that costs nothing to host and cannot break because a backend is down, and the same code to show what the pipeline produces. Once the data changes daily, the site also has to show new data without rendering every request against an API that scales to zero.

## Decision

The portal reads `API_MODE` and has two behaviours (`services/portal/lib/api-mode.ts`).

- **Offline, the default.** Pages are built from JSON files bundled in `services/portal/fixtures/`. No network and no API. The public site on Vercel runs this way today.
- **Online.** Server loaders call the API at `API_BASE_URL` directly and cache each response under one tag (`services/portal/lib/upstream.ts`). A page is rendered once and then served from the cache until something revalidates the tag. `POST /api/revalidate`, protected by `REVALIDATE_SECRET` as a bearer token, does that; the daily job calls it after a load ([0009](0009-daily-pipeline-design.md)). Each data page carries a freshness line whose element has `data-source`, `data-through` and `data-stale` attributes, read from the data that page was built from.

How online mode fails, as the portal's own report describes and tests it:

- The revalidate route checks the API's `/freshness` first and refuses, keeping the cached pages, when the API cannot be reached (502), is serving its bundled fixtures (409 `upstream_serving_fixtures`) or has a run in progress (409 `run_in_progress`). A wrong or missing token gets 401.
- Once a tag is revalidated, Next.js discards the cached pages; it does not keep serving the old copy while a rebuild fails. That is why the route checks the API before it revalidates.
- If the API fails while a page is being built, the loader falls back to the portal's fixtures, says so in the freshness line, and caches that page for five minutes only, so it is retried. Running under `next start`, the home page keeps a fallback until the next revalidation.
- A page load has a 7-second budget across its API requests, and a busy database's 503 with `Retry-After` is retried once if it fits.

The compose stack builds the portal in online mode. Nothing is reachable at build time, so the image's pages start as fixture fallbacks; the daily rehearsal revalidates them after its load. `scripts/acceptance.sh` checks the route's 401 and 200, that the home page then says `data-source="database"` with the rehearsal's last date, that a repeat request is served from the cache, and that the proxy routes under `/api/*` do not carry `X-Data-Source: fallback`.

## Consequences

- The public site is static in effect: fast, free to host and independent of anything I run.
- In online mode a visitor gets a cached page, so a cold API delays only the first render after a load, which the job triggers itself.
- The pages shown can be up to a day behind the database by design; the freshness line says how far.
- A fallback page is visible: its freshness line names the fixtures. The footer only names the configured mode.
- Two data paths mean two places a number can differ. The portal's parity tests compare every page online and offline against a running API.
