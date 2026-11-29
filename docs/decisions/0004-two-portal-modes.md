# 0004. Two modes for the portal: static fixtures and live proxying

## Context

I wanted a public site that costs nothing to host and cannot break because a backend is down, and I also wanted the same code to show what the full pipeline produces.

## Decision

The portal reads `API_MODE` and has two behaviours (`services/portal/lib/api-mode.ts`).

- **Offline, the default.** The portal serves JSON files bundled in `services/portal/fixtures/`. It needs no network and no API. The public site on Vercel runs this way.
- **Online.** The portal proxies requests to the API at `API_BASE_URL`, and falls back to the bundled fixture if the API does not answer within `API_TIMEOUT_MS` (default 10 seconds). The footer shows "Live Data" when the data came from the API.

The compose stack builds and runs the portal in online mode, and `scripts/acceptance.sh` checks that the home page says "Live Data", so a portal quietly serving fixtures cannot pass.

The bundled fixtures are snapshots made from the API's data by scripts in `services/portal/scripts/`.

## Consequences

- The public site is static in effect: fast, free to host and independent of anything I run.
- The same pages work in both modes, so a layout change is tested once.
- The public site never shows data from the running pipeline, only the last snapshot. A regeneration reaches it only after the snapshots are rebuilt and the portal is redeployed.
- The fallback hides outages from visitors. It is visible only in the footer and in `/health`.
- Two data paths mean two places a number can differ. The portal's own tests and the acceptance script cover the online path, and the snapshot scripts cover the offline one.
