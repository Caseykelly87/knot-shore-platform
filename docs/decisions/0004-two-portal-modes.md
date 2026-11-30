# 0004. Two modes for the portal: static fixtures and live proxying

## Context

I wanted a public site that costs nothing to host and cannot break because a backend is down, and I also wanted the same code to show what the full pipeline produces.

## Decision

The portal reads `API_MODE` and has two behaviours (`services/portal/lib/api-mode.ts`).

- **Offline, the default.** The portal serves JSON files bundled in `services/portal/fixtures/`. It needs no network and no API. The public site on Vercel runs this way.
- **Online.** The portal proxies requests to the API at `API_BASE_URL`, and falls back to the bundled fixture if the API does not answer within `API_TIMEOUT_MS` (default 10 seconds). A fallback response carries the header `X-Data-Source: fallback`, the portal logs an `upstream_unreachable` event and counts it in `portal_upstream_unreachable_total`. The footer reads "Live Data" in online mode whether or not a fallback happened, because the layout renders before a page's fetches return.

The compose stack builds and runs the portal in online mode. `scripts/acceptance.sh` checks that the home page renders and does not say "Demo Mode", and that the portal's `/api/*` endpoints return the canonical values. The fixtures hold the same numbers as the canonical files, so the values cannot show where they came from. The script therefore also fails if any of those responses carries `X-Data-Source: fallback`.

The bundled fixtures are snapshots made from the API's data by scripts in `services/portal/scripts/`.

## Consequences

- The public site is static in effect: fast, free to host and independent of anything I run.
- The same pages work in both modes, so a layout change is tested once.
- The public site never shows data from the running pipeline, only the last snapshot. A regeneration reaches it only after the snapshots are rebuilt and the portal is redeployed.
- The fallback hides outages from visitors. It is not visible in the footer. It shows in the `X-Data-Source: fallback` header on the `/api/*` response, in the `upstream_unreachable` log line and in `/api/health`, which does not fall back and answers 503 with status `upstream_unreachable`.
- Two data paths mean two places a number can differ. The portal's own tests and the acceptance script cover the online path, and the snapshot scripts cover the offline one.
