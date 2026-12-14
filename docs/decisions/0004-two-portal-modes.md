# 0004. Two modes for the portal: bundled fixtures and cached pages from the API

The offline half is superseded by [0014](0014-offline-mode-replays-captured-api-responses.md): offline pages replay the API's captured responses. Changed since: the public site on Vercel runs online against the live API ([0009](0009-daily-pipeline-design.md)); offline mode is the default for a deployment without `API_MODE` and the source of the fallback pages, not what the public site serves.

## Context

I wanted a public site that costs nothing to host and cannot break because a backend is down, and the same code to show what the pipeline produces. Once the data changes daily, the site also has to show new data without rendering every request against an API that scales to zero.

## Decision

The portal reads `API_MODE` and has two behaviours (`services/portal/lib/api-mode.ts`).

- **Offline, the default.** Pages are built from the API's captured `/summary/*` responses bundled in `services/portal/fixtures/api-snapshots/` ([0014](0014-offline-mode-replays-captured-api-responses.md)). No network and no API.
- **Online.** Server loaders call the API at `API_BASE_URL` directly; each API result is checked for shape and cached under one tag (`services/portal/lib/upstream.ts`). The five static data pages are rendered once and served from the cache; they re-render every hour from the cached results, which costs no API call and keeps the stale badge true, and in full when the tag is cleared. `POST /api/revalidate`, protected by `REVALIDATE_SECRET` as a bearer token, clears the tag and returns; it renders nothing. The caller then requests each data page, which renders it while the API is awake, and checks what it was built from: the five index and insight pages and a drilldown for every store and department the API lists (`/summary/stores`, `/summary/departments`), read at run time so that a store that opened after the portal's build is included. The daily job does both after a load ([0009](0009-daily-pipeline-design.md)). Each data page carries a freshness line whose element has `data-source`, `data-through` and `data-stale` attributes; the portal works out staleness itself at render time (data more than two days behind today's date in America/Chicago).

How online mode fails, as the portal's own report describes and tests it:

- The revalidate route checks the API's `/freshness` first and refuses, keeping the cached pages, when the API cannot be reached (502 `upstream_unavailable`), is serving its bundled fixtures (409 `upstream_serving_fixtures`) or has a run in progress (409 `run_in_progress`). A wrong or missing token gets 401, and a portal without `REVALIDATE_SECRET` answers 503. Only `run_in_progress` is worth retrying.
- Once the tag is cleared, Next.js discards the cached pages; it does not keep serving the old copy while a rebuild fails. That is why the route checks the API before it clears the tag, and why the caller renders and checks every listed page straight after a 200: a page that comes back from fixtures, or with another date, fails the job.
- If the API fails while a page is being built, the loader falls back to the portal's fixtures, says so in the freshness line, and the page lives for 300 seconds only, so it is retried. A fallback result is never stored in the data cache.
- A page load has a 20-second budget across its API requests, each request up to 15 seconds, long enough for the API on Cloud Run and its database to start from zero; the data pages set `maxDuration` to 30 seconds. A busy database's 503 with `Retry-After` is retried once if it fits.

The compose stack builds the portal in online mode. Nothing is reachable at build time, so the image's pages start as fixture fallbacks; the daily rehearsal revalidates and warms them after its load. `scripts/acceptance.sh` checks the route's 401 and 200, that every page on that list then says `data-source="database"` with the rehearsal's last date and is served from the cache on a repeat request, and that the proxy routes under `/api/*` do not carry `X-Data-Source: fallback`.

## Consequences

- An offline deployment is static in effect: fast, free to host and independent of anything I run. The public site runs online and falls back to the offline pages when the API is down.
- In online mode a visitor gets a cached page, so a cold API delays only the first render after a load, which the job triggers itself.
- The pages shown can be up to a day behind the database by design; the freshness line says how far.
- A fallback page is visible: its freshness line names the fixtures. The footer only names the configured mode.
- Offline pages replay the API's own answers, so a number is computed once, in the marts ([0013](0013-dbt-marts-are-the-serving-layer.md)). The portal's schema check compares the deployed API with its pinned OpenAPI copy, and the platform compares the committed snapshots with a fresh export.

## Status notes

- The store and department drilldowns are cached like the index pages; those in the portal's snapshots are prerendered, and any other id renders on its first request. The warm list holds every drilldown the API lists (23 pages for the reference chain, 39 on the knot-shore frozen window), and the daily job and the acceptance run check each one for `data-source="database"` and the expected date.
