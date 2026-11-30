# Knot Shore Grocery Platform

Retail analytics for a fictional chain of 8 grocery stores in the St. Louis
metro area. Four separately maintained services (a simulation engine, an
ETL with anomaly detection, a FastAPI service and a Next.js portal) run
together from one `docker compose up`.

**Live demo:** https://knot-shore-portal.vercel.app. That is the portal
alone, serving its bundled JSON fixtures. This repository runs the whole
pipeline locally and serves data produced during the run.

What one run produces:

- Daily data for 2024-01-01 to 2025-12-31 (731 days), seed 42: 5,848
  store-days and 58,421 department rows.
- 476 anomaly flags from nine detection rules.
- A second dataset over the same window at seed 43, used only to score
  the detection thresholds on data they were not fitted on.
- 2025 net sales of $231,189,103.51 across the 8 stores
  ($225,516,853.87 in 2024).

![Platform dashboard](docs/images/dashboard.png)

## Quick start

You need Git and Docker with Compose v2 (the `docker compose` command).

```bash
git clone --recursive https://github.com/Caseykelly87/knot-shore-platform.git
cd knot-shore-platform
docker compose up --build
```

If you cloned without `--recursive`, run `git submodule update --init`
first. Then open `http://localhost:3000` for the portal and
`http://localhost:8000/docs` for the API.

`docker compose down` stops the stack and keeps the data volumes.
`docker compose down -v` also deletes them, so the next `up` regenerates
everything. Run `down -v` after you change a submodule pin: the sim
engine skips dates whose folder already exists, so an old volume would
otherwise keep serving old data.

## Acceptance test

```bash
bash scripts/acceptance.sh
```

The script needs bash, curl and Docker, and runs under Git Bash on
Windows. It removes any earlier stack and its volumes, builds and starts
the stack, waits for the portal healthcheck, then checks through both the
API and the portal that `/health` reports mode `live` and that the 2025
net sales, the flag count and the store-day count equal the values above.
It checks that the API's detection report has a holdout block for seed
43 with 313 of 313 injected store-days caught and no false positives,
and that the warehouse service's `dbt build` exited 0, and prints dbt's
pass count. It fails if the portal's `/api/health`, `/api/dashboard-summary`,
`/api/anomalies` or `/api/store-metrics` response carries the header
`X-Data-Source: fallback`, which the portal sets when it serves a bundled
fixture because the API was unreachable. It prints `PASS` or the first failing check, followed by container state
and recent logs, and then removes the stack. `KEEP_UP=1 bash
scripts/acceptance.sh` leaves the stack running after a pass. The
`e2e-smoke` workflow runs the same script in CI.

## What `docker compose up` does

```mermaid
graph LR
    sim["sim-engine<br/>(one-shot, seed 42)"]
    hold["sim-engine-holdout<br/>(one-shot, seed 43)"]
    etl["etl<br/>(one-shot)"]
    wh["warehouse<br/>(one-shot, dbt)"]
    api["api :8000<br/>FastAPI"]
    portal["portal :3000<br/>Next.js"]
    browser(("Browser"))
    v1[("sim-output<br/>volume")]
    v1h[("sim-output-seed43<br/>volume")]
    v2[("canonical<br/>volume")]
    v3[("warehouse<br/>volume")]
    sim --> v1 --> etl
    hold --> v1h --> etl
    etl --> v2 --> api -->|HTTP| portal
    v2 --> wh --> v3
    browser -->|localhost:3000| portal
```

1. **Build.** Compose builds an image for each service from five
   Dockerfiles; the two sim services share one. Each build context is a
   submodule under `services/`, and each Dockerfile lives in this repo's
   `docker/` folder. The Python images use Python 3.12 and install pinned
   library versions; the warehouse image installs only the ETL's
   `requirements-warehouse.txt`, because dbt's pins conflict with the
   core ones. The portal image uses Node 22 and
   `pnpm install --frozen-lockfile`, then `next build` with standalone
   output. Every container runs as a non-root user.
2. **Volumes.** Compose creates four named volumes: `sim-output`,
   `sim-output-seed43`, `canonical` and `warehouse`. Each has one writer;
   `canonical` has two readers, the api and the warehouse.
3. **sim-engine** runs `init --seed 42` (stores, departments, calendar,
   promotion schedule) and then one `backfill` from 2024-01-01 for 731
   days. It writes `daily/YYYY/MM/DD/` folders with `store_summary.csv`,
   `department_sales.csv` and the ground-truth `anomaly_log.csv`, then
   exits. **sim-engine-holdout** runs the same image at the same time
   with `init` and `backfill` both at seed 43, over the same window,
   into `sim-output-seed43`.
4. **etl** starts only if both sim services exited 0. It reads both sim
   volumes read-only and runs `scripts/build_canonical_fixtures.py` with
   `--training-seed 42 --holdout-sim-output-root /data/sim-output-seed43
   --holdout-seed 43`. The script validates the CSVs, builds the
   parquets, runs the detection rules (with the sim's promotion schedule)
   and scores them against the anomaly log. It then runs the same rules,
   with the same thresholds, on the seed-43 tree and scores them against
   that tree's log, which becomes the `holdout` block of
   `detection_quality.json`. The four parquets come from seed 42 only.
   It writes everything to a staging folder and moves the five files into
   `canonical` only when every step succeeded, then exits.
5. **warehouse** starts only if etl exited 0. It runs `dbt build` on the
   ETL's `warehouse/` project: DuckDB reads the five files in `canonical`
   (read-only) where they sit, dbt builds staging views and mart tables
   and runs the data tests, and the database file is written to
   `warehouse` as `knot_shore.duckdb`. Nothing depends on it, so a
   failing model or test does not stop the api or the portal; the
   acceptance script checks its exit code.
6. **api** starts only if etl exited 0. It mounts `canonical` read-only;
   compose points one `*_PATH` variable at each of the five files. Its
   healthcheck calls `/health` on 127.0.0.1, which returns 503 if any
   file cannot be read.
7. **portal** starts once the api is healthy. The image is built with
   `API_MODE=online`, and compose runs it with `API_MODE=online` and
   `API_BASE_URL=http://api:8000`. Its server renders each data page
   per request from the API over the compose network, and serves its
   bundled fallback if the API takes longer than `API_TIMEOUT_MS`
   (optional, default 10000). The footer reads "Live Data". The offline
   demo on bundled fixtures is the Vercel deployment built from the
   portal repo, not this image. The healthcheck calls the portal's own
   `/api/health`, which relays the API's `/health`.
8. **Steady state.** sim-engine, sim-engine-holdout, etl and warehouse
   show `Exited (0)`; api and portal keep running and restart unless you
   stop them.

This is start ordering, not scheduling: the pipeline runs once per `up`,
with no retries, no schedule and no partial reruns.

## The portal

With the stack up, `http://localhost:3000` shows the data the pipeline
just produced.

The dashboard (`/`) gives platform-wide totals, the top stores and the
exception counts by severity.

![Dashboard](docs/images/dashboard.png)

Each store has its own page (`/stores/1` to `/stores/8`) with its sales,
departments and flags.

![Stores drilldown](docs/images/stores-drilldown.png)

The exceptions page (`/exceptions`) lists the detection flags and
filters them by severity, store and rule.

![Exceptions](docs/images/exceptions.png)

The about pages explain the engineering choices.

![About: engineering decisions](docs/images/about-decisions.png)

## Data contract

The `canonical` volume holds the five files the API serves:

| File | Grain | Rows |
|---|---|---|
| `store_daily_metrics.parquet` | store-day | 5,848 |
| `department_daily_metrics.parquet` | store-day-department | 58,421 |
| `anomaly_flags.parquet` | flag | 476 |
| `dim_stores.parquet` | store | 8 |
| `detection_quality.json` | one report | |

The department file is not a clean 8 x 10 x 731 grid: the sim injects
88 store-days with a missing department and 29 exact duplicate rows, and
the canonical files keep them so detection has something to find.

`zip`, `county_fips` and `sqft` are `int64` in `dim_stores.parquet`. The
API's `/dim-stores` returns `zip` and `county_fips` as 5-character
zero-padded strings.

## Health and modes

The API's `/health` lists each of the five files with its source (`live`
or `fixture`) and whether it can be read, and an overall
`grocery_pipeline.mode`:

- `live`: every file comes from its configured path. This is what compose
  should always show.
- `mixed`: some files fell back to the copies bundled in the API image.
- `fixture`: no live paths are configured or none exist.

This platform does not run the macro-economic database, so compose sets
no `DB_*` variables and `/health` reports
`macro_pipeline.status: "not_configured"` with overall status `healthy`.
The portal's `/api/health` relays the same body without filesystem
paths; when the portal runs on its own in offline mode it reports mode
`fixture` instead.

## Detection

The ETL defines nine rules, and all nine fire on this data:

| Rule | Grain | Flags |
|---|---|---:|
| `department_reconciliation` | department | 140 |
| `department_coverage` | department | 117 |
| `gross_margin_band` | department | 67 |
| `labor_pct_band` | store-day | 64 |
| `transactions_band` | store-day | 22 |
| `revenue_band` | store-day | 19 |
| `revenue_zscore_28d` | store-day, rolling 28 days | 19 |
| `yoy_comp` | store-day vs. 364 days earlier | 18 |
| `avg_ticket_band` | store-day | 10 |

Three rules target an anomaly type the sim injects, so they can be
scored against its log: together they find 295 of 297 injected
store-days, with no false positives across the 5,551 clean store-days.
The other six have no labelled anomalies to score against; their flags
are reported as unlabelled outliers (61 clean store-days are flagged
only by them). The band thresholds were derived from this same sim data
with the injected days left out, so these figures are a regression check
on the sim, not an estimate of accuracy on real data.

The report's `holdout` block scores the same rules, with the thresholds
unchanged, on the seed-43 dataset: they find 313 of 313 injected
store-days, with no false positives across 5,535 clean store-days. That
dataset has different anomaly counts, dates, stores and departments, so
it tests against fitting to the seed-42 instances. It does not test
other anomaly types, rates or size ranges, because the sim uses the same
ones for every seed. `detection_quality.json` states these limits in its
`scope` field.

![Detection quality](docs/images/detection-quality.png)

Decision record
[0005](docs/decisions/0005-thresholds-from-clean-store-days.md) explains
how the thresholds were derived and what the report does not show.

## Design decisions

Seven short records in [`docs/decisions`](docs/decisions/README.md) cover
the choices behind this platform: the seeded simulator, files as the
interface between services, the fixtures bundled in the API, the portal's
two modes, how detection thresholds are derived, the one-repository-per-
service layout and the one-shot batch run.

## Service repositories

Each submodule is its own repository with its own CI, tests and README.

| Service | Path | Repository |
|---|---|---|
| Simulation engine | [`services/sim-engine`](services/sim-engine) | [Knot-shore-grocery-simulation-engine](https://github.com/Caseykelly87/Knot-shore-grocery-simulation-engine) |
| ETL | [`services/etl`](services/etl) | [economic-data-etl](https://github.com/Caseykelly87/economic-data-etl) |
| API | [`services/api`](services/api) | [economic-data-api](https://github.com/Caseykelly87/economic-data-api) |
| Portal | [`services/portal`](services/portal) | [knot-shore-portal](https://github.com/Caseykelly87/knot-shore-portal) |

The portal's about pages explain the design in more depth:
[`/about/architecture`](http://localhost:3000/about/architecture),
[`/about/decisions`](http://localhost:3000/about/decisions),
[`/about/detection-quality`](http://localhost:3000/about/detection-quality),
[`/about/operations`](http://localhost:3000/about/operations) and
[`/about/lessons`](http://localhost:3000/about/lessons), plus one page per
service.

Each submodule is pinned to one commit. `branch = main` in `.gitmodules`
only tells `git submodule update --remote` which branch to move to; the
pin never moves on its own. To move a service forward after its change
is merged:

```bash
git submodule update --remote services/<name>
git add services/<name>
git commit -m "chore: bump <name> to <short-sha>"
```

The sim engine and the ETL share the CSV layout, and the ETL and the API
share the canonical files, so a change to that contract moves those pins
together.

## Checks

| Workflow | What it checks | Local equivalent |
|---|---|---|
| `e2e-smoke` | Builds and runs the stack and checks the served values, the holdout block, that the portal is not serving fixtures and the warehouse build | `bash scripts/acceptance.sh` |
| `byte-identity` | The API's bundled fixtures equal the ETL's five canonical files, and the constants the API copies from the ETL still match | `bash scripts/check_byte_identity.sh` and `python3 services/api/scripts/check_etl_contract.py services/etl` |
| `readme-guard` | This README's rule names, counts, window and about links, and the compose paths, against the pinned services | `python3 scripts/check_platform_readme.py` |

`e2e-smoke` and `byte-identity` skip changes that touch only Markdown or
`docs/`.

## Contributing

Branch, commit and check conventions are in [CONTRIBUTING.md](CONTRIBUTING.md).
Changes to this repository are listed in [CHANGELOG.md](CHANGELOG.md).

## Troubleshooting

- **First build is slow.** Expect several minutes: pip installs pandas
  and pyarrow in three images and dbt in the warehouse image, and the
  portal runs a full Next.js build.
  Later builds reuse cached layers.
- **Old numbers after a pin change.** Run `docker compose down -v` and
  start again (see Quick start).
- **Ports 3000 or 8000 in use.** Stop whatever holds them, or change the
  host side of `ports:` in `compose.yml`.

## How this was built

I built this project with AI coding assistance. I set the direction, made the design decisions and am responsible for the result.
