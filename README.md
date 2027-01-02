# Knot Shore Grocery Platform

Retail analytics for a fictional grocery chain in the St. Louis metro
area. Four separately maintained services (a simulation engine, an ETL
with anomaly detection, a FastAPI service and a Next.js portal) run
together with Postgres from one `docker compose up`.

The chain is data, not code
([0015](docs/decisions/0015-the-chain-is-data-not-code.md)): the
simulator reads a chain file (stores, profiles, sizes, open dates, seed)
and every other service follows whatever stores the data holds. Two
chains ship with the simulator. `reference-8` is the original eight
stores, the regression baseline and the default of this stack.
`knot-shore` is the live chain: 20 stores trading on 2024-01-01, two
openings a year after that, 24 stores open by 2025-12-31 and 34 by 2030.
One setting, `KS_CHAIN`, chooses the chain for the stack and for the
daily job.

**Live demo:** https://knotshore.caseykelly.dev. The portal reads
the API on Cloud Run, which reads a Neon Postgres database that this
repository's daily job loads (see [The live pipeline](#the-live-pipeline)).
If the API or the database is unavailable, the portal serves its bundled
JSON fixtures, which hold the knot-shore chain, and says so on the page.
The live database has held the knot-shore chain since 2026-12-10, when
its history was rebuilt in a Neon branch and the live API and the daily
job were moved to it, as the
[runbook](docs/runbook.md#switching-the-live-chain) describes
([0017](docs/decisions/0017-switch-the-live-chain-through-a-rebuilt-branch.md)).
This repository also runs the whole pipeline locally and serves data
produced during the run.

What one run of the stack produces with the default chain, `reference-8`:

- Daily data for 2024-01-01 to 2025-12-31 (731 days), seed 42: 5,848
  store-days and 58,421 department rows, as parquet files and in
  Postgres.
- 447 anomaly flags from nine detection rules.
- A second dataset over the same window at seed 43, used only to score
  the detection thresholds on data they were not fitted on.
- 2025 net sales of $231,189,103.51 across the 8 stores
  ($225,516,853.87 in 2024).
- Three more business days, 2026-01-01 to 2026-01-03, loaded the way
  the daily job loads them.

`bash scripts/acceptance.sh --chain knot-shore` runs the stack on six
weeks of the live chain instead (see [Acceptance test](#acceptance-test)).

![Platform dashboard](docs/images/dashboard.png)

_Dashboard, knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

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
everything. Run `down -v` after you change a submodule pin or
`KS_CHAIN`: the sim engine skips dates whose folder already exists, so
an old volume would keep serving old data, and it refuses (exit 2) a
volume whose manifest names another chain, seed or realism source, so
sim-engine stops the stack until the volume is removed.

## Acceptance test

```bash
bash scripts/acceptance.sh                     # reference-8, the frozen window
bash scripts/acceptance.sh --chain knot-shore  # six weeks of the live chain
```

The script needs bash, curl and Docker, and runs under Git Bash on
Windows. It sets the stack's settings for its mode (`KS_CHAIN`, the
window, the rehearsal's last date; see the header of `compose.yml`),
checks that both canonical file sets and the portal's OpenAPI copy are in
place (`scripts/check_byte_identity.sh`), removes any earlier stack and
its volumes, builds and starts the stack, waits for the portal
healthcheck, then checks the following. The values are those of the
default mode; the knot-shore mode's own values and its extra checks
follow the list.

- **The database.** The frozen window in Postgres equals both this run's
  canonical files and the committed ones, row for row and to the bit
  (`scripts/check_db_matches_canonical.py`); the daily rehearsal loaded
  the expected rows for 2026-01-01 to 2026-01-03; re-running 2026-01-03
  changed no row count; `gross_margin_band` flagged none of the
  store-days the sim left clean in those dates, under the thresholds in
  force from 2026-01-01; the latest run in `ops.pipeline_runs` succeeded.
- **The marts, before and during the rehearsal.** The first `dbt build`
  (frozen window) exited 0. Before the rehearsal started, every
  `/summary/*` request gave the same figures from the API, reading the
  marts, and from a second API instance that can read only the landing
  tables, and a fresh export of every answer equalled the snapshot
  manifest recorded for reference-8 (`docker/snapshots/reference-8`).
  The rehearsal then built the marts twice
  incrementally (after loading 2026-01-01 to 2026-01-03 and after
  re-running 2026-01-03), each build exited 0 and its duration is
  printed, and around each build the API answered from the landing tables
  before it and from the marts after it, with equal figures. The
  rehearsal checked that the database holds the chain before it loaded,
  that the trade areas counted exactly the stores the API lists, before
  and after the load, and that `/health` names the chain.
- **The API.** `/health` reports mode `database` with data through
  2026-01-03, its `recent_runs` newest first with the rehearsal's
  trigger `compose-rehearsal` on the newest, and `on_target` as a
  boolean, and `chain_id` `reference-8`; the net sales, the flag count
  and the store-day count on the frozen window equal the values above; the detection report has
  a holdout block for seed 43 with 313 of 313 injected store-days caught
  and no false positives; `/freshness` and each `/summary/*` endpoint
  answer from the database and say `served_from: mart`, as does
  `/health`, with every mart readable and current; the same requests to
  the landing-only instance give equal figures; the API's database
  sessions belong to `ks_reader`, the stack's stand-in for its read-only
  role.
- **The portal.** The same values through its proxy, `/api/health`
  relaying `served_from: mart`; none of its
  `/api/health`, `/api/dashboard-summary`, `/api/anomalies` or
  `/api/store-metrics` responses carries `X-Data-Source: fallback`, which
  the portal sets when it serves a bundled fixture because the API was
  unreachable; `POST /api/revalidate` answers 401 without the token and
  200 with it; each page on the warm list then says
  `data-source="database"` and `data-through="2026-01-03"` in its
  freshness line, every page but the detection-quality page also says
  `data-served-from="mart"`, and a repeat request is served from the page
  cache (up to ten requests half a second apart, since Next answers MISS
  until it has written the page); the footer says Live Mode. The warm list is read from the API,
  as the daily job reads it: the five index pages, then a drilldown for
  every store in `/summary/stores` (8 here) and every department in
  `/summary/departments` (10). `/departments`, `/exceptions` and
  `/about/detection-quality` answer 200, and `/stores/99`, `/stores/9`
  (no such store in this chain) and `/stores/1abc` answer 404.
- **Signed-in triage** ([0019](docs/decisions/0019-signed-in-triage-on-the-portal-subdomain.md)),
  once the pinned ETL has the triage schema and the pinned API its
  `/triage` routes. The run makes an RSA key pair for itself in the
  git-ignored `.local/triage-test-key`, gives the API the public half and
  signs session tokens with the private half, so no sign-in service is
  involved. A request with no token, an expired one or one minted for
  another origin answers 401. An analyst whom the owner added to the main
  workspace acknowledges the newest flag, changes its status with the
  version it read (an older version answers 409 `stale`), adds a note,
  and reads the audit trail the database wrote. A second user has no
  workspace, starts a demo, and sees none of the main workspace's rows,
  through the API and as `ks_app` in the database. `/summary/exceptions`
  answers the same before and after, apart from the time of the answer
  (`freshness.as_of`), and sets no cookie. Then
  `daily_job.py purge-demos` leaves the live demo alone, and deletes it
  and names its one user once it has expired (Clerk is skipped: no
  secret key exists here). With pins from before triage, the run checks
  only that `purge-demos` finds no triage schema and does nothing.
- **The marts' access and content.** `marts.department_summary` covers
  2026-01-03; `ks_reader` can select from every mart table when logged
  in with its own password, as the API is, and `ks_landing_reader` from
  none; and `dbt build --full-refresh` on the rehearsed database gives,
  table by table, the rows the incremental builds left (compared with
  `EXCEPT ALL` both ways in a scratch schema that is dropped
  afterwards).

**`--chain knot-shore`.** The frozen window is 2026-03-01 to 2026-04-11,
24 stores and 1,008 store-days ($82,878,080.57 of net sales, 73 flags,
the seed-43 holdout catching 44 of 44 injected store-days with no false
positive), and the rehearsal loads 2026-04-12 to 2026-04-14, which
crosses store 25's opening on 2026-04-13 (1,082 store rows, 10,810
department rows and 80 flags afterwards). Store 25 is not in the
portal's build, so it stands for any store that opens after the portal
was deployed. The run checks that before the load store 25 is in no
list, and its summary and its portal page answer 404; that after the
load it is listed, the warm list taken from the API held it, and its
page was built from the database through 2026-04-14; that the trade
areas on the API and on the landing-only instance count exactly the
stores listed (24 before, 25 after), so mart equals landing on the
open-store rules; that `/health` names `knot-shore`; and that store 26,
which opens on 2026-10-19, is a 404 page. No snapshot manifest is
recorded for a six-week window, so that comparison says so and is
skipped; the database is compared with this run's canonical files only,
since the ETL commits only the reference chain's. The warehouse checks
each listed year's net sales against the chain's published totals, and
six weeks hold no whole year, so this mode leaves the knot-shore totals
out of its dbt builds (`KS_DBT_VARS`). The canaries come from a run of
the same steps against the pinned services. This mode also runs the
portal's live schema test against the stack's API
(`LIVE_API_BASE_URL=http://127.0.0.1:8000 pnpm exec vitest run
tests/contract/live-api-schema.test.ts` in `services/portal`): every
summary request in the portal's snapshot manifest, which names stores 1
to 24, must answer with exactly the fields of the portal's OpenAPI copy
and pass the portal's runtime checks, and a skipped test fails the run.
So it needs Node 22 and pnpm 9 as well; it installs the portal's
packages from the lockfile before building the stack.

It prints `PASS` or the first failing check, followed by container state
and recent logs, and then removes the stack. `KEEP_UP=1 bash
scripts/acceptance.sh` leaves the stack running after a pass. The
`e2e-smoke` workflow runs both modes in CI, the knot-shore one after the
reference one so it reuses the built images, on top of the 12 to 18
minutes the reference run takes. Run outside Docker against the same
pins, the knot-shore mode's one-shot steps took 14 seconds (sim 6, ETL
3, dbt 5) and its rehearsal 1 minute 46 seconds, against 51 seconds and
3 minutes 48 seconds for the reference chain, so the second mode adds
its container start-up and a few minutes.

## What `docker compose up` does

```mermaid
graph LR
    sim["sim-engine<br/>(one-shot, seed 42)"]
    hold["sim-engine-holdout<br/>(one-shot, seed 43)"]
    etl["etl<br/>(one-shot)"]
    grants["read-role-grants<br/>(one-shot)"]
    pg[("postgres<br/>Postgres 16")]
    wh["warehouse<br/>(one-shot, dbt)"]
    gate["frozen-window-checks<br/>(one-shot)"]
    daily["daily<br/>(one-shot rehearsal)"]
    api["api :8000<br/>FastAPI, reads the marts"]
    apil["api-landing<br/>FastAPI, landing tables only"]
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
    pg --> wh --> pg
    pg --> api
    pg --> apil
    api --> gate
    apil --> gate
    wh --> gate
    gate --> daily
    daily --> pg
    api -->|HTTP| portal
    v2 -.->|fallback| api
    browser -->|localhost:3000| portal
```

1. **Build.** Compose pulls `postgres:16`, which the postgres and
   read-role-grants services use, and `python:3.12-slim`, which
   frozen-window-checks runs, and builds an image for each other
   service from six Dockerfiles; the two sim services share one, and
   api and api-landing build the same image. Each build context is a
   submodule under `services/`. Five Dockerfiles live in this repo's
   `docker/` folder; the api is built from the API repository's own
   `Dockerfile`, the image Cloud Run runs. The Python images
   use Python 3.12 and install pinned library versions: the ETL image
   installs the ETL's runtime pins only, the warehouse image only the
   ETL's `requirements-warehouse.txt` (dbt's pins conflict with the core
   ones), and the daily image builds the sim, the ETL and dbt into three
   virtual environments, as the daily workflow does on its runner. The
   portal image uses Node 22 and `pnpm install --frozen-lockfile`, then
   `next build` with standalone output. Every image built here runs as a
   non-root user.
2. **Volumes.** Compose creates four named volumes: `postgres-data`,
   `sim-output`, `sim-output-seed43` and `canonical`. The database is
   reachable only on the compose network, with a user and password that
   exist only for this stack (`compose.yml` says so).
3. **sim-engine** runs `init --chain $KS_CHAIN --seed 42` (every store
   of the chain with its open date, departments, calendar, promotion
   schedule) and then one `backfill` from `KS_WINDOW_START` for
   `KS_WINDOW_DAYS` days (2024-01-01 and 731 by default). It writes
   `daily/YYYY/MM/DD/` folders with `store_summary.csv`,
   `department_sales.csv` and the ground-truth `anomaly_log.csv`, with
   rows only for the stores open that day, then exits.
   **sim-engine-holdout** runs the same image at the same time with
   `init` and `backfill` both at seed 43, over the same window, into
   `sim-output-seed43`.
4. **etl** starts once Postgres is healthy and both sim services exited
   0. It runs `alembic upgrade head`, then
   `scripts/build_canonical_fixtures.py` with `--training-seed 42
   --holdout-sim-output-root /data/sim-output-seed43 --holdout-seed 43`
   (and the chain's own rules file, `config/chains/<chain>/`, when it has
   one, since that script does not read the sim's manifest),
   which validates the CSVs, builds the parquets, runs the detection
   rules (with the sim's promotion schedule), scores them against the
   anomaly log, scores the seed-43 tree with the same thresholds into
   the `holdout` block of `detection_quality.json`, and moves the five
   files into `canonical` only when every step succeeded. Last,
   `python -m src.grocery_cli backfill` runs the same ingest, validation
   and detection code over the seed-42 tree, picking the chain's rules
   from the sim's manifest, and loads the window into the `grocery`
   landing tables in one transaction.
5. **read-role-grants** runs once the etl exited 0:
   `docker/read-role-grants.sql`, as the database owner, gives
   `ks_reader` the grants the runbook lists for the API's production
   role, creates the empty `marts` schema and sets default privileges on
   it for `ks_reader`, and gives `ks_landing_reader` the same grants on
   the landing, run-log and macro tables and nothing on `marts`. Both are
   login roles Postgres creates on first start (`docker/postgres-init/`).
   So is `ks_app`, the role the API's triage routes connect as; it gets
   its grants from the ETL's revision 0008, which grants them when the
   role exists.
6. **warehouse** runs `dbt build` on Postgres with
   `KS_READ_ROLE=ks_reader` once read-role-grants exited 0: staging views
   and mart tables over the landing tables for the frozen window, the
   data tests, and the grants on the marts. The marts are built here,
   before anything asks the API for a summary.
7. **api** and **api-landing** start once read-role-grants exited 0. Both
   are the API repository's image. Compose gives `api` `ks_reader`'s URL,
   so it serves the landing tables (mode `database`) and reads the marts;
   it gets one `*_PATH` variable per canonical file (the detection report
   is always read from there, and the other four are what it serves if
   the database stops answering). `api-landing` connects as
   `ks_landing_reader`, which cannot read the marts, so it computes every
   `/summary/*` answer from the landing tables. It has no published port;
   only the checks talk to it. Healthchecks call `/health`. `api` also
   has the signed-in triage routes on, through their own pool as
   `ks_app`, for tokens from a local issuer signed by the key in
   `KS_TRIAGE_JWT_KEY` (set by the acceptance script; without it a triage
   request with a token answers 503 and nothing else changes).
8. **frozen-window-checks** runs once warehouse exited 0 and both APIs
   are healthy. It asks both for every `/summary/*` request
   (`scripts/check_mart_matches_landing.py`) and requires equal figures
   with `served_from` `mart` and `landing`, then
   `scripts/check_snapshots.sh` exports every answer with the API's own
   `scripts/export_summary_snapshots.py` and compares the manifest with
   the one recorded for the chain and window: `docker/snapshots/reference-8`
   for reference-8, the portal's committed snapshots for knot-shore over
   2024-01-01 to 2025-12-31 (what its offline mode replays). A window
   with no recorded manifest is said so and not compared. Both only hold
   while the database holds the frozen window, so they run before the
   rehearsal.
9. **portal** starts once the api is healthy. The image is built with
   `API_MODE=online`, and compose runs it with `API_MODE=online`,
   `API_BASE_URL=http://api:8000` and a local-only `REVALIDATE_SECRET`.
   Its data pages are cached and read from the API; no API is reachable
   while the image builds, so they start as fixture fallbacks until the
   first revalidation. The portal's offline mode, which replays the API's
   captured responses with no API, is not used by this image. The
   healthcheck calls the portal's own `/api/health`, which relays the
   API's `/health`.
10. **daily** starts once the portal is healthy and frozen-window-checks
    exited 0, and runs `scripts/rehearse_daily_job.sh`: the daily job's own
    steps (`scripts/daily_job.py`) for the business dates after the
    frozen window, through `KS_REHEARSAL_THROUGH` (2026-01-03 by
    default). It checks the database holds `KS_CHAIN`, asks the ETL which
    dates are pending, generates them with the sim in a fresh folder
    (`init`, then one `backfill` over the dates, both with `--chain`, without
    `KNOT_SHORE_DB_URL`), checks that a store opening on one of those
    dates is absent from the API and the portal, loads them with
    `run-daily`, and builds the marts incrementally with `dbt build` (no
    `--full-refresh`), checking before and after the build that the API
    answers from the landing tables and then from the marts with equal
    figures. It re-runs the last date with `backfill` and prints the row
    counts before and after, builds and checks again, counts flags on the
    store-days the sim left clean, then wakes the api, clears the
    portal's page cache, reads the warm list from the API, requests each
    page, and checks that the api and every one of those pages show the
    last date, that an opened store is listed and its page built from the
    database, that the trade areas count the listed stores and that
    `/health` names the chain. The daily image carries the sim, the ETL
    and dbt (`docker/daily.Dockerfile`).
11. **Steady state.** sim-engine, sim-engine-holdout, etl,
    read-role-grants, warehouse, frozen-window-checks and daily show
    `Exited (0)`; postgres, api, api-landing and portal keep running and
    the last three restart unless you stop them. A failed dbt build or
    a mart that disagrees with the landing tables stops the stack at
    frozen-window-checks, before the portal warms a page; acceptance
    checks every exit code.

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

_Dashboard, knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

Each store the API lists has its own page (`/stores/1` to `/stores/8`
for the reference chain) with its sales, departments and flags; a store
that opens after the portal was built gets its page on the first
request, and a store that has not opened is a 404.

![Stores drilldown](docs/images/stores-drilldown.png)

_Store 1 (Kirkwood), knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

Each department has a page of the same kind (`/departments/1` to
`/departments/10`).

![Department drilldown](docs/images/department-drilldown.png)

_Department 1 (Produce), knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

The exceptions page (`/exceptions`) lists the detection flags and
filters them by severity, store and rule.

![Exceptions](docs/images/exceptions.png)

_Exceptions, knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

The about pages explain the engineering choices.

![About: engineering decisions](docs/images/about-decisions.png)

_About: decisions, knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._

## Data contract

The `canonical` volume holds the five files the ETL publishes for the
stack's chain. For the reference chain they equal the ETL's committed
canonical files; the API bundles the same five files for the knot-shore
chain (16,081 store-days, 160,665 department rows, 1,199 flags, 34
stores), built by the same ETL script, and `bash
scripts/check_byte_identity.sh --rebuild` builds both chains from the
pinned sim and ETL and compares each with its copy. The reference
chain's files:

| File | Grain | Rows |
|---|---|---|
| `store_daily_metrics.parquet` | store-day | 5,848 |
| `department_daily_metrics.parquet` | store-day-department | 58,421 |
| `anomaly_flags.parquet` | flag | 447 |
| `dim_stores.parquet` | store | 8 |
| `detection_quality.json` | one report | |

The department file is not a clean 8 x 10 x 731 grid: the sim injects
88 store-days with a missing department and 29 exact duplicate rows, and
the canonical files keep them so detection has something to find.
`department_reconciliation` sums a store-day's department rows after
dropping exact duplicates, so a duplicated row is flagged once, by
`department_coverage`, and not a second time as a sales mismatch.

`dim_stores.parquet` lists every store of the chain, open or not, with
`street` and `subdivision` (no house numbers), `city`, `zip`,
`county_fips`, `region`, `trade_area_profile`, `sqft`, `open_date` and
`close_date`. `zip`, `county_fips` and `sqft` are `int64` there. The
API's `/dim-stores` returns `zip` and `county_fips` as 5-character
zero-padded strings, and lists a store only once the data reaches its
`open_date`.

In Postgres the ETL's Alembic migrations own the schema. The `grocery`
landing tables hold the same rows as the first four files, plus
`load_id` (the run that wrote the row) and `line_no` (its position within
the date), with no uniqueness on the natural key, so the duplicates stay.
`ops.pipeline_runs` has one row per load, with the `chain_id` it loaded;
the database's chain is that of the latest successful run that named
one, and a load of another chain is refused. dbt builds
`grocery_staging` views and `marts` tables from them: three incremental
daily-grain marts (`store_day`, `department_day`, `exception_list`) and
the serving marts the `/summary/*` endpoints read, each under an
enforced dbt contract
([0013](docs/decisions/0013-dbt-marts-are-the-serving-layer.md)); each
build records the landing load it read in `marts.mart_builds`, one row
per serving mart, which the API compares with the landing tables to
decide whether a mart is current. A store counts from its `open_date`:
trade areas and department store counts include only stores open in the
window. `scripts/check_schema_contract.py` checks that the tables the API
reads match the migrations, the marts' contracts and the table the
warehouse's macros create, at the pinned commits, column by column,
type by type, and that a column the API declares NOT NULL is NOT NULL
there too.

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

`grocery_pipeline.served_from` says what the `/summary/*` endpoints answer
from: `mart` when every dbt mart the API reads is readable and current,
`landing` when at least one is not (the same figures, computed from the
landing tables), `fixture` without a database; `grocery_pipeline.marts`
lists each mart's state, and each summary response carries its own
`served_from`. `grocery_pipeline.chain_id` names the chain the database
holds. `grocery_pipeline.recent_runs` lists the last seven
pipeline runs, newest first, with the chain and the trigger each recorded
(`cloud-scheduler`, `github-schedule`, `manual`, or `compose-rehearsal` in
the compose stack), and `on_target` says whether the data has reached
`target_data_through`. `landing` is normal between a load and its build; the
[runbook](docs/runbook.md#when-the-api-answers-from-the-landing-tables)
says what to do when it persists.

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
| `department_coverage` | department | 117 |
| `department_reconciliation` | department | 111 |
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

Each rule has its own floor in the report's `floors` block: the three
scored rules need a recall of at least 0.99 (0.95 for
`gross_margin_band`) and a false-positive rate of at most 0.001, and
each of the other six may flag at most 6 clean store-days per 1,000. The
ETL's build checks every rule on the training seed and the seed-43
holdout (`floor_checks`) and publishes nothing when one breaks there.
The `time_holdout` block scores the rules, unrefit, on a later seed-42
tree over 2026-12-01 to 2027-11-30, the year after the thresholds were
fitted: every injected store-day is caught (147 of 147) with no false
positive, and `labor_pct_band` flags 13.0 clean store-days per 1,000,
above its ceiling, because the sim raises labor cost every January. That
year's checks are shown as pass or fail and never block the build; the
live labor band is left as it is until data from 2027 exists to refit
it.

![Detection quality](docs/images/detection-quality.png)

_Detection quality, knot-shore chain, 2024-01-01 to 2025-12-31: the portal's offline build, which replays the API's answers for that window._ The figures above it are the reference chain's; the page shows the knot-shore chain's own.

Decision record
[0005](docs/decisions/0005-thresholds-from-clean-store-days.md) explains
how the thresholds were derived and what the report does not show.

## Design decisions

Eighteen short records in [`docs/decisions`](docs/decisions/README.md)
cover the choices behind this platform: the seeded simulator, files as
the interface from the simulator to the ETL, the fixtures bundled in the
API, the portal's two modes, how detection thresholds are derived, the
one-repository-per-service layout, the one-shot compose run, the hosting
and its costs, the daily pipeline's design, the simulator's economic
fixture, dbt on Postgres, the 2026 threshold revision, dbt marts as the
serving layer, the portal's offline mode replaying captured API
responses, the chain as data, the Cloud Scheduler dispatch of the daily
run, switching the live chain through a rebuilt Neon branch, and the
nightly copy to BigQuery for analysis.

## The live pipeline

The live system adds one simulated business day each day: a GitHub
Actions workflow in this repository
(`.github/workflows/daily-pipeline.yml`) runs the pinned sim and ETL
against a Neon Postgres database, rebuilds the dbt marts, wakes the API
on Cloud Run and asks the portal on Vercel to revalidate its cached
pages. It runs only while the repository variable
`LIVE_PIPELINE_ENABLED` is `true`. It has been in operation since
2026-12-02; its first run loaded 2026-01-01 through 2026-12-01 (335
dates) in about five minutes. A Google Cloud Scheduler job dispatches it
at 10:07 UTC (`scripts/setup_cloud_scheduler.sh` sets the job up), and
the workflow's own cron at 11:23 UTC is the backup, because GitHub
starts scheduled runs on a best-effort basis and can start one hours
late or drop it ([0016](docs/decisions/0016-cloud-scheduler-dispatches-the-daily-run.md)).
Because the job fills every missing date, a later run does the day's
load if the earlier one did not happen. Otherwise it finds nothing to
load, and when the API already serves its target date, the run before
succeeded and every mart is current, it skips the dbt build and the
warm-up and only checks the pages. Every run records what started it
(`cloud-scheduler`, `github-schedule` or `manual`) in its job summary
and in `ops.pipeline_runs.trigger`.

- One chain per database: the job loads the chain its GitHub
  environment's `KS_CHAIN` names (`knot-shore` when unset) and stops
  before generating anything if the database holds another one; history
  loaded before runs recorded a chain is the reference chain. The ETL
  picks the chain's detection rules from the sim's manifest. A store
  opens on its date with no change anywhere. `KS_CHAIN` may also be the
  path of a chain folder (`chain.yaml`, plus `detection_rules.yaml` for a
  trade-area profile of its own, which the job hands to the ETL).
- The sim generates the dates to load in one `backfill` process. On two
  cores the 1,073 knot-shore dates from 2024-01-01 to 2026-12-08 take
  112 seconds.
- One transform path: the database load runs the same ingest,
  validation and detection code that writes the canonical files.
- Gap-fill: each run loads every date from the day after the last loaded
  one through yesterday in America/Chicago, one transaction per date. A
  manual run can re-load a date range.
- The macro refresh (FRED, BLS and USDA ERS) runs after the grocery
  load and records its own status. One or two failures in a row are a
  warning; when the last 3 runs that tried it all failed, the job fails
  after the portal's pages are refreshed. A scheduled run also counts
  the runs its own trigger started, so a backup run that succeeds does
  not hide a refresh that fails every morning.
- The dbt build is incremental (no `--full-refresh`) and runs under the
  ETL's run lock, so no load can commit between two marts' watermark
  reads. If the lock's session is lost during the build and a load
  commits meanwhile, the step fails. The job summary shows how long it
  took and dbt's pass, warning and error counts.
- After every dbt build, also one a failing test stopped, `build-marts`
  runs the ETL's `python -m src.dbt_results record`, which writes the
  build and each test's result to `ops.dbt_builds` and
  `ops.dbt_test_results` (the API's `/health/pipeline` and the portal's
  pipeline page read them). Recording never fails the job: a recorder
  that fails, is missing from the pinned ETL or runs past 60 seconds
  leaves a "dbt results not recorded" warning on the run, and the step's
  outcome is dbt's alone.
- After the load and the dbt build, the job clears the portal's cached
  pages, reads the warm list from the API (the five index pages, every
  store in `/summary/stores` and every department in
  `/summary/departments`: 39 pages on the knot-shore frozen window, 49
  with all 34 stores), requests the first page alone and then four at a
  time, logging each page's time, and fails unless the API's
  `/freshness` and every one of those pages show the database and the
  new date. No
  answer, 502 and 504 from the portal are retried with backoff, since a
  cold API makes the portal answer 502. A page the portal built from its
  fixtures stays cached for 300 seconds and is rendered again on the
  first request after that, so the job waits that out and reads only
  that page again (at most two recovery rounds); the other pages are not
  touched. A page showing the database with another date needs a clear,
  so the job clears the cache again and warms every page again (at most
  three re-clears). The summary counts the rounds, re-clears and retries
  and names the pages.
- A failed step fails the job and leaves its run row `failed`, and the
  workflow opens an issue (or comments on the open one) so the owner is
  emailed. A dispatch GitHub refuses (a disabled workflow, an expired
  token) starts no run; a Cloud Monitoring alert the owner sets up with
  `scripts/setup_scheduler_alert.sh` emails about that. A run that finds
  another load in progress loads nothing and does not fail.
- Detection thresholds are revised from 2026-01-01, because the
  simulated economy moved out of the range the 2024 and 2025 bands were
  fitted on ([0012](docs/decisions/0012-dated-threshold-revision.md)).
- After a successful load, a separate job copies the landing tables and
  marts to BigQuery with free batch loads and builds the same-store
  sales models in `bigquery/` there, every query capped in bytes billed.
  It cannot fail or hold up the run, and it is off until the repository
  variable `BQ_EXPORT_ENABLED` is `true` ([docs/bigquery.md](docs/bigquery.md),
  [0018](docs/decisions/0018-nightly-bigquery-export.md)). The written
  analysis is [Same-store sales](docs/analysis/same-store-sales.md).
- After the dbt build, the job purges the expired demo workspaces of
  signed-in triage and deletes, at Clerk, the accounts the demo sign-up
  made for them (`purge-demos`); anyone signed in another way is kept. It
  cannot fail the run, does nothing before the ETL has the triage schema,
  and logs counts, never user ids
  ([0019](docs/decisions/0019-signed-in-triage-on-the-portal-subdomain.md)).

The job's steps are in `scripts/daily_job.py`, the same code the compose
`daily` service runs. Setup, re-runs, backfills, failures, secret
rotation and restores are in the [runbook](docs/runbook.md); the reasons
are in decisions [0008](docs/decisions/0008-hosting-on-free-tiers.md) to
[0012](docs/decisions/0012-dated-threshold-revision.md),
[0016](docs/decisions/0016-cloud-scheduler-dispatches-the-daily-run.md),
[0017](docs/decisions/0017-switch-the-live-chain-through-a-rebuilt-branch.md),
[0018](docs/decisions/0018-nightly-bigquery-export.md) and
[0019](docs/decisions/0019-signed-in-triage-on-the-portal-subdomain.md).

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
| `e2e-smoke` | Builds and runs the stack and checks the database, the marts, the API, the portal and the marts' access and content as described under [Acceptance test](#acceptance-test), for the reference chain and then for a short knot-shore window, where it also runs the portal's live schema test against the stack's API (needs Node 22 and pnpm) | `bash scripts/acceptance.sh` and `bash scripts/acceptance.sh --chain knot-shore` |
| `byte-identity` | Both canonical file sets are complete and the portal's copy of the API's `openapi.json` equals the API's; the constants the API copies from the ETL still match; the API's read models match the ETL's migrations, the marts' dbt contracts and `marts.mart_builds`; and, rebuilt from the pinned sim and ETL, with the time-based holdout's later tree (about five minutes), the reference chain's files equal the ETL's and the knot-shore chain's equal the API's; and the portal's offline snapshots equal a fresh export from the pinned API | `bash scripts/check_byte_identity.sh [--rebuild]`, `python3 services/api/scripts/check_etl_contract.py services/etl`, `python3 scripts/check_schema_contract.py` and, in `services/api`, `python scripts/export_summary_snapshots.py --out ../portal/fixtures/api-snapshots --check` |
| `readme-guard` | This README's rule names, counts, window and about links, the default window in compose and the Dockerfiles, and the API paths, against the pinned services | `python3 scripts/check_platform_readme.py` |
| `scripts` | ruff, mypy and the unit tests for `scripts/` (no network, no database), on Ubuntu and on Windows with Git Bash, and a pip-audit of `requirements-dev.txt` that fails on any advisory not accepted in `.github/pip-audit-allowlist.txt`; it also runs when any workflow file changes, since the tests check the workflows | `pip install -r requirements-dev.txt`, then `ruff check .`, `mypy`, `python -m pytest` and `pip-audit --strict -r requirements-dev.txt` |
| `ci` | Not a check of its own: on every pull request it runs each workflow above whose files changed, and its `gate` job fails when any of them failed or was cancelled. `gate` is the one check to require on `main` | none |
| `daily-pipeline` | Not a check: the live system's daily load, dispatched at 10:07 UTC by Cloud Scheduler with a cron at 11:23 UTC as the backup, which runs only while `LIVE_PIPELINE_ENABLED` is `true` | see the [runbook](docs/runbook.md) |
| `redetect` | Not a check: started by hand on `main`, it detects a loaded range of the production database again with the pinned ETL's rules; a dry run by default, which reports the flags per rule before and after and keeps nothing, and a kept run dispatches `daily-pipeline` to rebuild the marts, refresh the pages and export | see the [runbook](docs/runbook.md#detect-a-range-again) |

`e2e-smoke` and `byte-identity` skip changes that touch only Markdown or
`docs/`, on a push by their own filters and on a pull request through `ci`.

## Contributing

Branch, commit and check conventions are in [CONTRIBUTING.md](CONTRIBUTING.md).
Changes to this repository are listed in [CHANGELOG.md](CHANGELOG.md).

## Troubleshooting

- **First build is slow.** Expect several minutes: pip installs pandas
  and pyarrow in four images and dbt in two (warehouse and daily), and the
  portal runs a full Next.js build. Later builds reuse cached layers.
- **The stack stops at `daily`.** `docker compose logs daily` shows the
  rehearsal's steps; each prints a `rehearsal` line before it runs, and
  each comparison of the API with the landing-only instance prints a
  `mart check` line, with the first differing figure on failure.
- **`daily` never starts.** It waits for `frozen-window-checks`.
  `docker compose logs warehouse frozen-window-checks`: a dbt model or
  test that failed, a summary whose figures differ between the marts and
  the landing tables (the output names the request and the first
  differing field), or a snapshot manifest that no longer equals what
  the API serves. For knot-shore the manifest is the portal's and is
  regenerated with `python scripts/export_summary_snapshots.py --out
  <portal>/fixtures/api-snapshots` in the API repository; for
  reference-8 it is `docker/snapshots/reference-8/manifest.json`, the
  manifest the same script writes with `--base-url` against an API on a
  reference-8 database.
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
