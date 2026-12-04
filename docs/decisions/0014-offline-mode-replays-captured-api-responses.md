# 0014. Offline mode replays captured API responses

Supersedes the offline half of [0004](0004-two-portal-modes.md).

## Context

The portal's offline mode, the public site's default, rebuilt every summary page from row fixtures (store-days, department rows, flags) with TypeScript that repeated the API's arithmetic: periods, the de-duplication of department rows, weighted margins, rankings. Online and offline mode were two computations of the same page, and tests compared them.

## Decision

Offline mode serves the API's own answers, captured once.

- `scripts/export_summary_snapshots.py` in the API repository writes every `/summary/*` response the portal needs for the frozen window (the dashboard, the stores index and each store, the departments index and each department, the default exceptions list) to `services/portal/fixtures/api-snapshots/`, without the `freshness` and `served_from` envelope, with sorted keys and the floats as the API writes them, and a `manifest.json` that lists each file's SHA-256 and the store and department ids.
- The portal reads those files through the same mappers it uses for live answers, and its generated store and department id lists, which drive `generateStaticParams` and the warm list, come from the snapshots of `/summary/stores` and `/summary/departments`.
- The platform keeps the snapshots honest. The `frozen-window-checks` service runs the export script with `--check --base-url` against the stack's API while it serves the frozen window from the marts, and fails unless the portal's committed manifest equals a fresh export. `scripts/check_byte_identity.sh` fails if the portal's copy of the API's `openapi.json`, from which the portal generates its payload types, differs from the API's.

## Consequences

- Offline pages show exactly what the API gives for the same data, because they are the same figures. The portal has no aggregation code for the summary pages.
- Refreshing the offline site is a command in the API repository and a commit in the portal, not an edit to TypeScript. A new frozen window means new snapshots.
- The portal still bundles the row fixtures its `/api/*` proxy routes serve when the API is unreachable, and its raw row types are still hand-written.
- Offline pages say `data-source="portal-fixture"`; they carry no `data-served-from`, so acceptance cannot mistake a portal fallback for an API answer.
