# Knot Shore Grocery Platform

Retail analytics for a fictional chain of 8 grocery stores in the St. Louis
metro area. Four separately maintained services (a simulation engine, an
ETL with anomaly detection, a FastAPI service and a Next.js portal) run
together with Postgres from one `docker compose up`.

**Live demo:** https://knot-shore-portal.vercel.app. The portal reads
the API on Cloud Run, which reads a Neon Postgres database that this
repository's daily job loads (see [The live pipeline](#the-live-pipeline)).
If the API or the database is unavailable, the portal serves its bundled
JSON fixtures and says so on the page. This repository also runs the
whole pipeline locally and serves data produced during the run.

What one run produces:

- Daily data for 2024-01-01 to 2025-12-31 (731 days), seed 42: 5,848
  store-days and 58,421 department rows, as parquet files and in
  Postgres.
- 476 anomaly flags from nine detection rules.
- A second dataset over the same window at seed 43, used only to score
  the detection thresholds on data they were not fitted on.
- 2025 net sales of $231,189,103.51 across the 8 stores
  ($225,516,853.87 in 2024).
- Three more business days, 2026-01-01 to 2026-01-03, loaded the way
  the daily job loads them.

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
the stack, waits for the portal healthcheck, then checks:

- **The database.** The frozen window in Postgres equals both this run's
  canonical files and the committed ones, row for row and to the bit
  (`scripts/check_db_matches_canonical.py`); the daily rehearsal loaded
  the expected rows for 2026-01-01 to 2026-01-03; re-running 2026-01-03
  changed no row count; `gross_margin_band` flagged none of the
  store-days the sim left clean in those dates, under the thresholds in
  force from 2026-01-01; the latest run in `ops.pipeline_runs` succeeded.
- **The API.** `/health` reports mode `database` with data through
  2026-01-03; the 2025 net sales, the flag count and the store-day count
  on the frozen window equal the values above; the detection report has
  a holdout block for seed 43 with 313 of 313 injected store-days caught
  and no false positives; `/freshness` and each `/summary/*` endpoint
  answer from the database; the API's database sessions belong to
  `ks_reader`, the stack's stand-in for its read-only role.
- **The portal.** The same values through its proxy; none of its
  `/api/health`, `/api/dashboard-summary`, `/api/anomalies` or
  `/api/store-metrics` responses carries `X-Data-Source: fallback`, which
  the portal sets when it serves a bundled fixture because the API was
  unreachable; `POST /api/revalidate` answers 401 without the token and
  200 with it; each page the portal lists in `PAGES_TO_WARM` then says
  `data-source="database"` and `data-through="2026-01-03"` in its
  freshness line and a repeat request is served from the page cache; the
  footer says Live Mode. That list is the five index pages and every
  store and department drilldown (`/stores/1` to `/stores/8`,
  `/departments/1` to `/departments/10`), and the run fails if the
  drilldowns are missing from it. `/departments`, `/exceptions` and
  `/about/detection-quality` answer 200, and `/stores/99` and
  `/stores/1abc` answer 404.
- **The warehouse.** `dbt build` on Postgres exited 0 (dbt's pass count
  is printed), `marts.department_summary` covers 2026-01-03, `ks_reader`
  can read it when logged in with its own password, as the API is, and
  `/summary/departments` still answers from the database. The API's
  answer does not say whether the mart or the landing tables produced
  it.

It prints `PASS` or the first failing check, followed by container state
and recent logs, and then removes the stack. `KEEP_UP=1 bash
scripts/acceptance.sh` leaves the stack running after a pass. The
`e2e-smoke` workflow runs the same script in CI.

## What `docker compose up` does

```mermaid
graph LR
    sim["sim-engine<br/>(one-shot, seed 42)"]
    hold["sim-engine-holdout<br/>(one-shot, seed 43)"]
    etl["etl<br/>(one-shot)"]
    grants["read-role-grants<br/>(one-shot)"]
    pg[("postgres<br/>Postgres 16")]
    daily["daily<br/>(one-shot rehearsal)"]
    wh["warehouse<br/>(one-shot, dbt)"]
    api["api :8000<br/>FastAPI"]
    portal["portal :3000<br/>Next.js"]
    browser(("Browser"))
    v1[("sim-output<br/>volume")]
    v1h[("sim-output-seed43<br/>volume")]
    v2[("canonical<br/>volume")]
    sim --> v1 --> etl
    hold --> v1h --> etl
    etl --> v2
    etl --> pg
    etl --> grants --> pg
    daily --> pg
    pg --> wh --> pg
    pg --> api -->|HTTP| portal
    v2 -.->|fallback| api
    browser -->|localhost:3000| portal
```

1. **Build.** Compose pulls `postgres:16`, which the postgres and
   read-role-grants services use, and builds an image for each other
   service from six Dockerfiles; the two sim services share one. Each
   build context is a submodule under `services/`. Five Dockerfiles live
   in this repo's `docker/` folder; the api is built from the API
   repository's own `Dockerfile`, the image Cloud Run runs. The Python images
   use Python 3.12 and install pinned library versions: the ETL image
   installs the ETL's runtime pins only, the warehouse image only the
   ETL's `requirements-warehouse.txt` (dbt's pins conflict with the core
   ones), and the daily image builds the sim and the ETL into two
   virtual environments, as the daily workflow does on its runner. The
   portal image uses Node 22 and `pnpm install --frozen-lockfile`, then
   `next build` with standalone output. Every image built here runs as a
   non-root user.
2. **Volumes.** Compose creates four named volumes: `postgres-data`,
   `sim-output`, `sim-output-seed43` and `canonical`. The database is
   reachable only on the compose network, with a user and password that
   exist only for this stack (`compose.yml` says so).
3. **sim-engine** runs `init --seed 42` (stores, departments, calendar,
   promotion schedule) and then one `backfill` from 2024-01-01 for 731
   days. It writes `daily/YYYY/MM/DD/` folders with `store_summary.csv`,
   `department_sales.csv` and the ground-truth `anomaly_log.csv`, then
   exits. **sim-engine-holdout** runs the same image at the same time
   with `init` and `backfill` both at seed 43, over the same window,
   into `sim-output-seed43`.
4. **etl** starts once Postgres is healthy and both sim services exited
   0. It runs `alembic upgrade head`, then
   `scripts/build_canonical_fixtures.py` with `--training-seed 42
   --holdout-sim-output-root /data/sim-output-seed43 --holdout-seed 43`,
   which validates the CSVs, builds the parquets, runs the detection
   rules (with the sim's promotion schedule), scores them against the
   anomaly log, scores the seed-43 tree with the same thresholds into
   the `holdout` block of `detection_quality.json`, and moves the five
   files into `canonical` only when every step succeeded. Last,
   `python -m src.grocery_cli backfill` runs the same ingest, validation
   and detection code over the seed-42 tree and loads 2024-01-01 to
   2025-12-31 into the `grocery` landing tables in one transaction.
5. **read-role-grants** runs once the etl exited 0:
   `docker/read-role-grants.sql`, as the database owner, gives
   `ks_reader` the grants the runbook lists for the API's production
   role. **api** starts once that exited 0. Compose sets `DATABASE_URL`
   to `ks_reader`'s URL, so it serves the landing tables (mode
   `database`) with only those grants, and points one
   `*_PATH` variable at each canonical file: the detection report is
   always read from there, and the other four are what it serves if the
   database stops answering. Its healthcheck calls `/health`.
6. **portal** starts once the api is healthy. The image is built with
   `API_MODE=online`, and compose runs it with `API_MODE=online`,
   `API_BASE_URL=http://api:8000` and a local-only `REVALIDATE_SECRET`.
   Its data pages are cached and read from the API; no API is reachable
   while the image builds, so they start as fixture fallbacks until the
   first revalidation. The portal's offline mode, which serves bundled
   fixtures with no API, is not used by this image. The
   healthcheck calls the portal's own `/api/health`, which relays the
   API's `/health`.
7. **daily** starts once the portal is healthy, and runs
   `scripts/rehearse_daily_job.sh`: the daily job's own steps
   (`scripts/daily_job.py`) for the business dates after the frozen
   window, through 2026-01-03. It asks the ETL which dates are pending,
   generates them with the sim in a fresh folder (`init`, then
   `run --date`, without `KNOT_SHORE_DB_URL`), loads them with
   `run-daily`, re-runs the last date with `backfill` and prints the row
   counts before and after, counts flags on the store-days the sim left
   clean, then wakes the api, clears the portal's page cache, requests
   each page the portal lists to warm, and checks that the api and every
   one of those pages show 2026-01-03.
8. **warehouse** starts once daily exited 0 and runs `dbt build` on
   Postgres with `KS_READ_ROLE=ks_reader`: staging views and mart tables
   over the landing tables, the data tests, and the grants on the marts.
   `ks_reader` is a login role Postgres creates on first start
   (`docker/postgres-init/`). Nothing depends on the warehouse, so a
   failing model or test does not stop the api or the portal; the
   acceptance script checks its exit code.
9. **Steady state.** sim-engine, sim-engine-holdout, etl,
   read-role-grants, daily and warehouse show `Exited (0)`; postgres, api and portal keep running and
   the last two restart unless you stop them.

This is start ordering, not scheduling: the stack runs once per `up`,
with no retries and no schedule.

## The portal

With the stack up, `http://localhost:3000` shows the data the pipeline
just produced. Each data page has a freshness line naming its source
(the database, the API's fixtures or the portal's own) and the date the
data runs through, with a stale badge when that date is more than two
days old; the stack's data ends at 2026-01-03, so it shows the badge.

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

The `canonical` volume holds the five files the ETL publishes, which are
also the API's bundled fixtures:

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

In Postgres the ETL's Alembic migrations own the schema. The `grocery`
landing tables hold the same rows as the first four files, plus
`load_id` (the run that wrote the row) and `line_no` (its position within
the date), with no uniqueness on the natural key, so the duplicates stay.
`ops.pipeline_runs` has one row per load. dbt builds `grocery_staging`
views and `marts` tables from them. `scripts/check_schema_contract.py`
checks that the tables the API reads match the migrations and the marts
at the pinned commits.

## Health and modes

The API's `/health` reports an overall `grocery_pipeline.mode`, the date
the data runs through, the last pipeline run and, for each data set, its
source:

- `database`: `DATABASE_URL` is set and the landing tables have rows.
  This is what compose should always show.
- `live`, `mixed` or `fixture`: no usable database; the grocery data
  comes from the configured file paths, some of them, or the copies
  bundled in the API image. `reason` says why the database was not used
  (`not_configured`, `unreachable`, `error` or `empty`; `error` is a
  database that answered with an error, such as a missing grant).

`/freshness` returns the same source, data-through date and last run on
its own, plus `stale`, which is true in database mode when the data is
more than two days behind today's date in America/Chicago. The compose
stack's data ends at 2026-01-03, so it reports `stale: true`; that is
expected locally.

The macro tables exist in the compose database (the migrations create
them) but stay empty, because the stack does not call FRED or BLS. The
portal's `/api/health` relays the API's body; when the portal runs on
its own in offline mode it reports mode `fixture` instead.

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

Twelve short records in [`docs/decisions`](docs/decisions/README.md)
cover the choices behind this platform: the seeded simulator, files as
the interface from the simulator to the ETL, the fixtures bundled in the
API, the portal's two modes, how detection thresholds are derived, the
one-repository-per-service layout, the one-shot compose run, the hosting
and its costs, the daily pipeline's design, the simulator's economic
fixture, dbt on Postgres and the 2026 threshold revision.

## The live pipeline

The live system adds one simulated business day each day: a GitHub
Actions schedule in this repository
(`.github/workflows/daily-pipeline.yml`) runs the pinned sim and ETL
against a Neon Postgres database, rebuilds the dbt marts, wakes the API
on Cloud Run and asks the portal on Vercel to revalidate its cached
pages. It runs only while the repository variable
`LIVE_PIPELINE_ENABLED` is `true`. It has been in operation since
2026-12-02; its first run loaded 2026-01-01 through 2026-12-01 (335
dates) in about five minutes. It is scheduled twice a day, at 11:23 and
15:47 UTC. GitHub starts scheduled runs on a best-effort basis and can
drop one; because the job fills every missing date, the second run does
the day's load if the first did not fire, and otherwise finds nothing to
load and only refreshes the pages.

- One transform path: the database load runs the same ingest,
  validation and detection code that writes the canonical files.
- Gap-fill: each run loads every date from the day after the last loaded
  one through yesterday in America/Chicago, one transaction per date. A
  manual run can re-load a date range.
- The macro refresh (FRED, BLS and USDA ERS) runs after the grocery
  load and records its own status. One or two failures in a row are a
  warning; when the last 3 runs that tried it all failed, the job fails
  after the portal's pages are refreshed.
- After the load and the dbt build, the job clears the portal's cached
  pages, requests each page the portal lists to warm (23, the
  drilldowns included), and fails unless the API's `/freshness` and
  every one of those pages show the database and the new date. No
  answer, 502 and 504 from the portal are retried with backoff, since a
  cold API makes the portal answer 502.
- A failed step fails the job and leaves its run row `failed`. A run
  that finds another load in progress loads nothing and does not fail.
- Detection thresholds are revised from 2026-01-01, because the
  simulated economy moved out of the range the 2024 and 2025 bands were
  fitted on ([0012](docs/decisions/0012-dated-threshold-revision.md)).

The job's steps are in `scripts/daily_job.py`, the same code the compose
`daily` service runs. Setup, re-runs, backfills, failures, secret
rotation and restores are in the [runbook](docs/runbook.md); the reasons
are in decisions [0008](docs/decisions/0008-hosting-on-free-tiers.md) to
[0012](docs/decisions/0012-dated-threshold-revision.md).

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

Each submodule is pinned to one commit: the last commit of the service
branch that was merged, which stays reachable from the service's `main`
because service pull requests are merged with a merge commit. The pin
never moves on its own; `branch = main` in `.gitmodules` only names the
branch `git submodule update --remote` would follow. To move a service
forward after its pull request is merged:

```bash
git -C services/<name> fetch origin
git -C services/<name> checkout <last commit of the merged branch>
git add services/<name>
git commit -m "chore: pin <name> to <what the change brings>"
```

The sim engine and the ETL share the CSV layout, the ETL and the API
share the canonical files and the database schema, so a change to those
contracts moves the pins together.

## Checks

| Workflow | What it checks | Local equivalent |
|---|---|---|
| `e2e-smoke` | Builds and runs the stack and checks the database, the API, the portal and the warehouse as described under [Acceptance test](#acceptance-test) | `bash scripts/acceptance.sh` |
| `byte-identity` | The API's bundled fixtures equal the ETL's five canonical files, the constants the API copies from the ETL still match, and the API's read models match the ETL's migrations and marts | `bash scripts/check_byte_identity.sh`, `python3 services/api/scripts/check_etl_contract.py services/etl` and `python3 scripts/check_schema_contract.py` |
| `readme-guard` | This README's rule names, counts, window and about links, the compose and Dockerfile windows, the API paths and the sim pins, against the pinned services | `python3 scripts/check_platform_readme.py` |
| `scripts` | ruff, mypy and the unit tests for `scripts/` (no network, no database) | `pip install -r requirements-dev.txt`, then `ruff check .`, `mypy` and `python -m pytest` |
| `daily-pipeline` | Not a check: the live system's daily load, scheduled at 11:23 and 15:47 UTC, which runs only while `LIVE_PIPELINE_ENABLED` is `true` | see the [runbook](docs/runbook.md) |

`e2e-smoke` and `byte-identity` skip changes that touch only Markdown or
`docs/`.

## Contributing

Branch, commit and check conventions are in [CONTRIBUTING.md](CONTRIBUTING.md).
Changes to this repository are listed in [CHANGELOG.md](CHANGELOG.md).

## Troubleshooting

- **First build is slow.** Expect several minutes: pip installs pandas
  and pyarrow in four images and dbt in the warehouse image, and the
  portal runs a full Next.js build. Later builds reuse cached layers.
- **The stack stops at `daily`.** `docker compose logs daily` shows the
  rehearsal's steps; each prints a `rehearsal` line before it runs.
- **Old numbers after a pin change.** Run `docker compose down -v` and
  start again (see Quick start).
- **The api never becomes healthy.** `docker compose logs
  read-role-grants api`. A `42501` SQLSTATE in the api's log is a
  privilege `ks_reader` lacks; the grants are in
  `docker/read-role-grants.sql`, and an existing volume keeps the role
  as it was first created, so run `docker compose down -v` after
  changing `docker/postgres-init/`.
- **Ports 3000 or 8000 in use.** Stop whatever holds them, or change the
  host side of `ports:` in `compose.yml`.

## How this was built

I built this project with AI coding assistance. I set the direction, made the design decisions and am responsible for the result.
