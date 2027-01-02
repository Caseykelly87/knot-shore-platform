# Changelog

All notable changes to this repository are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The submodule
pins are part of this repository, so a pin change is listed as a change.

## [Unreleased]

### Changed

- Pins: etl 5efc001, api 3195959, portal 6a2f8c6; sim-engine stays at
  bf976a1. The ETL's `department_reconciliation` counts an exact
  duplicate department row once, each rule has its own floor in the
  detection report (blocking the build on the training seed and the
  seed-43 holdout), and the report scores a time-based holdout on
  2026-12-01 to 2027-11-30 that is shown but never blocks; the API
  serves the floors, their checks and a verdict read from them; the
  portal's detection-quality page shows them and states the labor band
  result on the later year as a finding, and it picks up the portal's
  accessibility, chart and demo sign-up changes merged since 0a10791.
- `docker/snapshots/reference-8/manifest.json`: the reference chain's
  store, dashboard and exception answers over the frozen window, with
  29 fewer reconciliation flags; the department answers are unchanged.
- `scripts/acceptance.sh` and the README: 447 reference flags (was 476)
  and 450 after the rehearsal (was 479); 73 flags in the knot-shore
  window (was 78) and 80 after its rehearsal (was 85); 1,199 knot-shore
  flags in the API's files (was 1,289); `department_reconciliation` 111
  (was 140). The holdout figures are unchanged.
- `check_byte_identity.sh --rebuild` also generates each chain's later
  seed-42 tree (2025-12-02, 729 days) and passes the time-based holdout
  options, so the rebuilt `detection_quality.json` carries the
  `time_holdout` block; the `byte-identity` rebuild job's limit is 25
  minutes (was 15).
- Runbook, "Re-run a day": later dates whose look-back windows read a
  re-loaded date are detected again in the same transaction (since the
  ETL's revision 0009 pin).

- Triage sign-in is by username and password only. The runbook's
  "Signed-in triage" section and decision 0019 drop GitHub sign-in; the
  runbook gives the owner's account steps, the analyst statement with a
  read-only check, and a new part, "When every visitor is signed out: a
  wrong secret key", on the Dec 23 to 25, 2026 outage and how to see it in
  the response headers. Decision 0019 is marked on in production since
  Dec 25, 2026.

### Added

- The `redetect` workflow and `daily_job.py redetect`: started by hand on
  `main`, it detects a loaded range of the production database again
  with the pinned ETL's rules, in the daily workflow's concurrency group
  and under the ETL's run lock. It is a dry run unless unticked, and its
  job summary shows the flags per rule before and after, the dates whose
  flags change and the triage rows left without their flag; a kept run
  dispatches the daily workflow, which rebuilds the marts, refreshes the
  pages and exports to BigQuery. The runbook's "Detect a range again"
  gives the steps.
- Decision 0021: per-rule detection floors, a time-based holdout, the
  labor band left unrefit until 2027 data, and detecting the live
  history again only on purpose.
- Decision 0020: unique keys on the landing tables, and why department
  rows keep the sim's exact duplicates with no natural key. Decision
  0009 notes the change.
- Signed-in exception triage in the local stack and the daily job
  (decision 0019). The compose stack creates `ks_app`, the role the
  API's `/triage` routes connect as, before the ETL migrates, and turns
  the routes on in the `api` service with a local issuer and the public
  half of a key pair that `scripts/acceptance.sh` makes for each run in
  the git-ignored `.local/triage-test-key`. Once the pinned ETL has the
  triage schema and the pinned API its routes, the acceptance run signs
  its own session tokens and checks the round trip: tokens refused when
  missing, expired or minted for another origin; an analyst added to
  the main workspace acknowledges a flag, changes its status with the
  version it read (and is refused with an older one), adds a note and
  reads the audit trail; a second user's demo shows none of the main
  workspace's rows, through the API and as `ks_app` in the database;
  `/summary/exceptions` answers the same before and after (apart from
  `freshness.as_of`) and sets no cookie; and `purge-demos` deletes the
  demo once it has expired.
- `daily_job.py purge-demos` and the step "Purge expired triage demos"
  after the dbt build: runs `triage.purge_expired_demos()` as the owner
  and deletes at Clerk, with the secret `CLERK_SECRET_KEY`, each user it
  returns whose account the demo sign-up made; anyone signed in another
  way (GitHub) is kept and counted. It does nothing before the ETL's
  revision 0008,
  skips Clerk with a warning when the secret is not set, never fails the
  run (`continue-on-error`, and a Clerk error is a warning) and logs
  counts, never user ids. The job summary has a row for it.
- `docs/runbook.md`, "Signed-in triage": turning triage on and off, the
  purge, rotating the Clerk keys and what to do when the demo limit is
  reached. Decision 0019 records the design.

- `build-marts` records every dbt build's results after the build, also
  for a build a failing test stopped, with the ETL's `python -m
  src.dbt_results record` (the dbt start time as `--not-before`, the load
  id read before the build). A recorder that fails, is missing or runs
  past 60 seconds only prints a "dbt results not recorded" warning.
- `docs/runbook.md`: deploying the portal during an API outage with
  `PUBLISH_FIXTURE_PAGES`, and what to do when the portal's deploy check
  fails. The settings table lists `PUBLISH_FIXTURE_PAGES` and the portal
  repository's `PORTAL_URL`.
- A nightly export to BigQuery: the `export` job in `daily-pipeline.yml`
  runs after a successful production load, copies 21 tables with batch
  loads (`scripts/export_bigquery.py`, schemas in
  `scripts/bq_tables.py`), and builds the same-store sales models in
  `bigquery/` with dbt, every query capped at 200,000,000 bytes billed.
  It cannot fail the run, opens an issue after three failed exports in
  a row, and is off until `BQ_EXPORT_ENABLED` is `true`. Setup is in
  `docs/bigquery.md`, the reasons in decision 0018, the analysis in
  `docs/analysis/same-store-sales.md`. A `bigquery` workflow tests the
  export and builds the models on DuckDB from a hand-worked fixture.
- A `compare-portal-snapshots` job in the `byte-identity` workflow: the
  pinned API's `export_summary_snapshots.py --check`, run on its bundled
  files, must equal the portal's committed offline snapshots.
- `.mailmap`, which shows the owner's older commit addresses under one
  identity.
- Tests for the `plan` command's date limits, for a load whose macro
  command exits 1, and for the API's not-serving 503 on the warm list
  and in `verify`.

### Changed

- `scripts/check_schema_contract.py` reads the ETL's revision 0008: a
  migration may keep its statements in a module-level tuple of strings
  and f-strings over module-level string constants, `JSONB` is a known
  column type, and `INSERT`, `SELECT`, `GRANT`, `REVOKE`, `CREATE
  FUNCTION`, `CREATE TRIGGER`, `CREATE POLICY` and `ALTER TABLE ...
  ENABLE ROW LEVEL SECURITY` are passed over as statements that change no
  table's columns.
- README: the live demo is at https://knotshore.caseykelly.dev, the
  portal's public address. The Vercel address still serves the same
  deployment.
- Pins: sim-engine bf976a1, etl 5512e2c, api 7f89471, portal 0a10791
  (the sim's init, run and backfill refuse a folder made with another
  chain, seed or realism source, or one with date folders and no
  readable manifest, and the sim writes its files atomically; the ETL
  loads the quarterly wage index, fails a macro run on an empty series
  and records a run before the macro refresh; the API answers 503
  instead of its files while a configured database is not serving and
  names its source and date on every answer; the portal passes those
  answers on and shows unknown values as unknown). The 2.2.1 fixes on
  top: the sim reports version 2.2.1 and refuses dates its manifest does
  not list; the ETL writes series metadata atomically and reads a broken
  file as empty; the API answers its documented body while the database
  is busy and masks the message of an unhandled error; the portal waits
  for a cold API before building from fixtures, does not retry a 503
  that has no Retry-After, and carries the API's current OpenAPI
  document. Then: the sim ships its economic fixture inside the package
  (`src/knot_shore/seed_data/economic`); the ETL runs the macro upserts
  and the mart rebuild in one transaction and rejects infinite or NaN
  sales and counts at ingest; the portal has error pages for the
  dashboard, stores and departments index pages, and `/api/metrics`
  answers only a bearer token that matches `METRICS_TOKEN` (404
  otherwise). Then: the portal runs on Next 16.5.1 and React 19.3, shows
  a loading state on `/exceptions`, and its error pages' Try again
  renders the page again from the server. Then: the API answers
  `GET /health/pipeline` (recent runs with the dates each loaded, run
  totals, freshness, each mart's last build and the row count of every
  table it reads) and turns on startup CPU boost for its Cloud Run
  deploy; the portal shows that answer on a new `/pipeline` page, retries
  once when Cloud Run answers 500 for a cold API, wakes the API before a
  Vercel build and stops a production build that would publish fixture
  pages; the sim reports version 2.3.0; the sim, API and portal run
  their pull request checks through one gate. Then: the ETL's revision
  0007 adds `ops.dbt_builds` and `ops.dbt_test_results` and its
  `python -m src.dbt_results record` command, which `build-marts`
  already calls, so every daily dbt build's results are stored from the
  first run after this pin (the job's `migrate` step applies 0007); the
  API adds `dbt_builds` and `dbt_problems` to `/health/pipeline`; the
  portal's `/pipeline` page shows a dbt tests check, the newest builds
  and the tests that did not pass; the ETL, the portal and the sim give
  the live demo's address as https://knotshore.caseykelly.dev. Then:
  the sim rejects `--mix` weights that are not finite and parses
  `chain.yaml` from the bytes it hashes; the ETL's macro refresh takes
  its dates in America/Chicago, as the grocery side does; the API's row
  endpoints count and page in one snapshot, its grocery file cache keeps
  no frame read while the file changed, and its Deploy workflow deploys
  only commits that change what the service runs; the portal's
  `/pipeline` page marks a missing value with "n/a" and says a mart that
  records no build time is rebuilt on every build, and its offline
  routes take their rule ids from the rule catalog. Then: the ETL's
  revision 0008 adds the `triage` schema (workspaces, members, triage
  state, notes and an audit log written by triggers, under row-level
  security) and grants it to `ks_app` when that role exists, so the
  job's `migrate` step applies it and `purge-demos` runs from the first
  run after this pin; the API adds the `/triage` routes, which answer
  404 while `TRIAGE_ENABLED` is off, and its `openapi.json` gains them
  (the portal's copy matches); the portal adds sign-in and the triage
  pages at `/triage`, which answer 404 while `TRIAGE_ENABLED` is off,
  and leaves the public pages unchanged. Then: the portal's triage pages
  open the demo with a full page load, show "Signed in as" and the
  username in the header, format a flag's values by the rule's unit,
  give times in Central time, remove a demo account that could not
  start, and log failed actions and a sign-in check that fails for a
  configuration reason, such as a wrong `CLERK_SECRET_KEY`; sign-in is
  by username and password only; the sim reports version 2.5.0. Then:
  the ETL's revision 0009 adds unique keys to the landing tables
  (decision 0020), which the job's `migrate` step applies; a reload of a
  date inside the loaded window detects again the later dates whose
  look-backs read it, and `python -m src.grocery_cli redetect` does the
  same for a range when started on purpose (the daily job never runs
  it).
- A sim output folder is tied to the chain, seed and realism source its
  `manifest.json` records: the pinned sim refuses (exit 2) a `run` or
  `backfill` into a folder made with others. The daily job, the daily
  rehearsal and `check_byte_identity.sh --rebuild` always write to a
  fresh folder per chain and seed, so they are unaffected. A compose
  volume reused after a change of `KS_CHAIN` or of the sim pin now stops
  the stack at `sim-engine` instead of keeping old dates; `docker
  compose down -v` starts afresh.
- The ETL's revision 0006 adds `raw.dim_series.frequency`; the job's
  `migrate` step applies it.
- The sim's library pins have one source, the sim's own
  `requirements.txt`: the sim and daily images, the daily workflow and
  the `byte-identity` rebuild install it, then the sim editable without
  dependencies.
- Every workflow gives its token read-only contents permission by
  default (the alert job alone may write issues), and every action is
  pinned to a full commit hash with its release in a comment.
- The daily pipeline's `actions/cache` (v6.1.0) and
  `google-github-actions/auth` (v3.0.0) pins, both of which run on
  Node 24. The earlier pins targeted Node 20, which the runners warn is
  deprecated.
- The `scripts` workflow audits `requirements-dev.txt` with pip-audit and
  fails on any advisory not accepted, with a reason, in
  `.github/pip-audit-allowlist.txt` (none today).
- The acceptance script checks that the rehearsal warmed as many pages
  as the API lists.
- README: the live chain is knot-shore since 2026-12-10, and the
  screenshots are of that chain, each captioned with chain and window.
  Decision records 0004, 0007, 0010, 0013 and 0014 say what later work
  changed; 0017 records the switch. The runbook calls the switch's
  command-line steps "operator" steps and keeps the dispatch token's
  settings and dates in the owner's private notes.
- Pull requests run one workflow, `ci.yml`. Its `changes` job lists the
  changed files with `git diff` and runs `byte-identity`, `e2e-smoke`,
  `bigquery` and `scripts` only when their own files changed, as their
  push filters do; `readme-guard` always runs. Its `gate` job always runs
  and fails when any of them failed or was cancelled, and it is the one
  check to require on `main`. The five check workflows keep their push
  triggers, take `workflow_call` in place of `pull_request`, and each
  names its own concurrency group, since a called workflow sees the
  caller's name. Before, a pull request that changed only Markdown
  started no check but the README guard, so a required check never
  reported. `tests/test_ci_gate.py` checks the triggers, the gate and the
  changes job's decisions.

### Fixed

- `daily_job.py macro-check` no longer lets the backup run hide a macro
  refresh that fails every morning. It counted failures in a row over
  every run, so on Dec 19 and 20, 2026 the 10:07 UTC refresh failed both
  days, the backup run succeeded in between, and the count read 1 each
  time; it could not reach 3. A scheduled run now also counts the runs
  its own trigger started (`cloud-scheduler` or `github-schedule`) and
  fails when the last 3 of those that tried the refresh all failed. The
  count over every run is unchanged, and a run by hand uses only that
  one. The step "Check the macro refresh" passes the trigger, the error
  names it, and the job summary's "Macro refresh" row shows both counts.
- `scripts/check_schema_contract.py` reads a `UUID` column. The ETL's
  revision 0007 keys `ops.dbt_builds` on dbt's invocation id, and before
  this the check stopped on it ("type not understood"), so the
  `byte-identity` workflow would fail on any pin that takes that ETL.
- `scripts/acceptance.sh` accepts the two lines of the purge of an
  expired demo in either order. `purge-demos` prints "1 user left with
  no workspace" to standard output and its `CLERK_SECRET_KEY` warning to
  standard error, the script reads both through one pipe, and it
  required the count first, so `e2e-smoke` failed whenever the warning
  arrived first, as it did on `main` after the sign-in pin.
- `build-marts` reads the newest load id in the grocery landing tables
  before the dbt build. If releasing the run lock fails afterwards (its
  session was lost, so the server let the lock go during the build), it
  reads it again and fails the step when a load committed in between,
  instead of only warning.
- `status` takes the load step's run ids (`--run-ids`) and reports the
  newest of those runs, so a load started elsewhere after this job's
  load is not checked as this job's run by `quiet-check` and `verify`.
  Without ids it still reports the newest run row.
- `check_schema_contract.py` compares nullability for the marts too: a
  column the API declares NOT NULL must be NOT NULL in the dbt contract
  (a `not_null` or `primary_key` constraint, or the model's primary key).
- The page-wait figures in the runbook, `compose.yml`, the workflow's
  comments and decision 0004 follow the portal's cold-start fix: 15
  seconds a request, 20 seconds a page and a 30-second page limit
  (`maxDuration`). The warm step's 30-minute limit, sized for 355 pages
  at 8 seconds, now covers up to 129 pages at 30 seconds; today's 41
  need at most 19 minutes.
- A `Retry-After` header on a 503 from the API is kept between 0 and 30
  seconds, and one that is not a finite number (`nan`, `inf`) gives the
  step's own backoff. A negative or `nan` value used to stop the step
  with an error from `time.sleep`.
- The sim-engine and daily images no longer copy the sim's top-level
  `seed_data` folder, which the pinned sim removed: its economic fixture
  is package data under `src/knot_shore/seed_data/` and comes with
  `src`.
- The acceptance script's page-cache check waits for a HIT: up to ten
  requests per page, half a second apart (`scripts/page_cache.sh`),
  where it used to send three back to back. Next answers MISS until it
  has written a freshly rendered page to its cache, and a request that
  arrives during the write gets that MISS too; three immediate requests
  could all land in that window, which failed the e2e-smoke run on main
  once. Only HIT passes, and a failure lists the header of every
  request.
- The settings step of the daily and export jobs masks the database
  password at any length, in its written and decoded forms. Before, only
  parts longer than three characters were masked, so a short password
  could appear in a log; the length rule still holds for the user, host
  and database name.
- The BigQuery export's load jobs name the table schema and no longer
  set `decimal_target_types`. BigQuery refuses a load job that sets both
  ("Cannot specify both decimal target types and schema"), so the first
  real export (daily-pipeline run 44) loaded none of the seven landing
  tables. NUMERIC columns stay exact: the Parquet files carry them as
  decimal(38, 9), NUMERIC's own precision and scale. The export's tests
  now run its own BigQuery class against an in-memory client that
  refuses the jobs BigQuery documents as invalid (both settings at once,
  a partition decorator whose rows fall outside it or whose format is
  wrong, a change of partitioning, more than four or unclusterable
  clustering columns, a null in a required column, a decimal NUMERIC
  cannot hold, a missing dataset).

### Removed

- `docker/requirements-sim-engine.txt` and the README guard's check that
  compared it with the sim image.

## [2.1.0] - 2026-12-10

The changes since 1.2.0, released as 1.3.0, 1.4.0, 2.0.0 and 2.1.0.

### Added

- `KS_CHAIN` chooses the chain everywhere in this repository. The compose
  stack reads it with `KS_WINDOW_START`, `KS_WINDOW_DAYS`,
  `KS_WINDOW_END`, `KS_REHEARSAL_THROUGH` and `KS_DBT_VARS` (defaults: the
  reference-8 run as before); the daily job reads it from its GitHub
  environment (`knot-shore` when unset) and passes `--chain` to every sim
  command, with no seed: the chain file holds it.
- `daily_job.py chain-check`, run before anything is generated: it stops
  when the database holds another chain than `KS_CHAIN`, or holds
  history from before runs recorded a chain (the reference chain) and
  `KS_CHAIN` is another. The database's chain is the ETL's: that of the
  latest run naming one that succeeded or committed dates. `status`
  reports it.
- `scripts/acceptance.sh --chain knot-shore`: six weeks of the live chain
  (2026-03-01 to 2026-04-11) and a rehearsal across store 25's opening
  on 2026-04-13, which checks the store is absent from the API and the
  portal before the load and listed, warmed and built from the database
  after it, that the trade areas count only the listed stores on both
  API instances, that `/health` names the chain and that an unopened
  store's page is a 404. The `e2e-smoke` workflow runs it after the
  reference run.
- `rehearsal_figures.py openings`, `store`, `trade-areas` and `chain`,
  which the rehearsal uses for those checks in both modes.
- `scripts/check_snapshots.sh` and `docker/snapshots/reference-8/manifest.json`:
  the frozen-window check compares the stack's answers with the snapshot
  manifest recorded for its chain and window (the portal's own for
  knot-shore).
- `check_byte_identity.sh --rebuild` builds both chains' canonical files
  from the pinned sim and ETL and compares each with its committed copy;
  the `byte-identity` workflow runs it as a second job.
- A `cutover` target for a manual run of the daily workflow: it loads and builds the database of the GitHub environment
  `cutover` and touches nothing live. The runbook's "Switching the live
  chain" and decision record 0017 describe the cut-over that uses it:
  the live API is pinned to its secret version first (the API
  repository's variable `DATABASE_URL_SECRET_VERSION`), so the switch
  and the rollback are each one traffic move. "Release order for the
  chain-aware release" puts the releases and the switch on one day.
- `KS_DBT_VARS`, passed to the dbt build as `--vars` when set; only the
  short knot-shore mode sets it.
- `KS_CHAIN` may name a chain folder (`chain.yaml`, plus
  `detection_rules.yaml` for a trade-area profile of its own): the job
  passes its absolute path to the sim, reads its id through the sim's
  chain loader for `chain-check`, and gives the ETL its rules file.
- `daily_job.py quiet-check`: a scheduled run with nothing to load,
  while the API's `/health` says `on_target: true`, the run before it
  succeeded and every mart is current, skips the dbt build and the
  warm-up and still checks the pages.
- An `alert` job in the daily workflow opens an issue, or comments on
  the open one, when a run fails.
- `scripts/setup_scheduler_alert.sh`: a Cloud Monitoring alert, set up
  by the owner, that emails when an attempt of the Cloud Scheduler
  dispatch fails (a disabled workflow, an expired token).
- `scripts/acceptance.sh --chain knot-shore` runs the portal's live
  schema test against the stack's API and fails on a skipped test; the
  `e2e-smoke` workflow sets up Node 22 and pnpm for it.
- A Windows job in the `scripts` workflow.

### Changed

- Pins: sim-engine 58a3d00, etl 2688763, api a9f5cf8, portal fac470b
  (the sim's 64-character chain id, dependency lock and an init manifest
  that names the chain; the ETL's fourth-profile support and a
  store-dimension refresh on every run, only from output that names its
  chain; the API's exceptions filters; the portal's paged exceptions
  page).
- The pages the job warms and checks come from the API at run time: the
  five index pages, every store in `/summary/stores` and every
  department in `/summary/departments`. The copied list of 23 paths and
  the README guard that held it equal to the portal's build list are
  gone. The first page is requested alone, the rest four at a time, and
  each page's time is logged; the revalidate step writes the page count
  and needs `--api-url`. The step's limit is 20 minutes (14.4 minutes
  worst case at 49 pages; the arithmetic is in the workflow).
- The job summary shows the environment, `KS_CHAIN`, the chain the
  database holds and the number of pages warmed.
- `check_byte_identity.sh` no longer compares the ETL's canonical files
  with the API's fixtures, which now hold different chains; without
  options it checks that each set is complete. The API's copy of the
  ETL's `trade_area_profiles.csv` beside its fixtures is allowed and
  must equal the ETL's file.
- `check_schema_contract.py` reads `ALTER TABLE ... RENAME COLUMN` (the
  column keeps its place and type), passes over `UPDATE`, and reads
  `marts.mart_builds` from the warehouse macro that creates it.
- The sim and ETL images take the chain and window from the environment;
  the ETL image gives the canonical build the chain's own rules file.
  The README guard checks the default window in compose and both images.
- Decision record 0015 (the chain is data) is implemented; 0004 and 0009
  say where the warm list comes from.
- `daily_job.py generate` runs the sim's `backfill` once over the range
  instead of `run` every seven days: 1,073 knot-shore dates take 2 sim
  processes and 112 s on two cores, against 155 processes and 194 s,
  with byte-identical files for every date.
- A page the portal rendered from its fixtures is recovered on its own:
  the job waits out the portal's 300 s fallback lifetime and reads that
  page again, for at most two rounds, instead of clearing every page.
  A page from the database with another date still leads to a re-clear.
  The revalidate step writes its recovery rounds; its limit is 30
  minutes, sized for 355 pages.
- The daily workflow keeps one backup cron (11:23 UTC), restores the
  sim, ETL and dbt environments from the Actions cache keyed on their
  requirement files, and runs the sim's `init` on a run with nothing to
  load, so the ETL refreshes the store dimension.
- `daily_job.py generate` without `--start` and `--end` writes only the
  sim's dimension files (`init`).
- The `scripts` workflow also runs when any workflow file changes, since
  its tests check the workflows.
- Runbook: wait for runs in flight after pausing the job in the switch
  and the rollback; set `DATABASE_URL_SECRET_VERSION` only after the
  tagged revision checks out; alerts and dated reminders for the token
  and the 60-day schedule limit; the mart currency rule reads
  `marts.mart_builds`; the macro restore names USDA ERS.

### Fixed

- The shell-script tests run on Windows: one `find_bash` in
  `tests/conftest.py` finds Git Bash (never System32's WSL launcher) and
  puts its folder on PATH, and the byte-identity fixtures are written
  with LF endings.

## [1.2.0] - 2026-12-06

### Added

- A `postgres` service (Postgres 16, named volume, healthcheck) with
  credentials that exist only on the compose network.
- The ETL service migrates the database with Alembic and loads the seed-42
  window into the landing tables after publishing the canonical files.
- A `daily` one-shot service that runs the daily job's steps for
  2026-01-01 to 2026-01-03 once the portal is up, re-runs the last date,
  then wakes the API, clears the portal's page cache, warms and checks
  each page the portal lists in `PAGES_TO_WARM`, and checks the API.
  Its image (`docker/daily.Dockerfile`) builds the sim and the ETL into two
  virtual environments, as the daily workflow does.
- `scripts/daily_job.py`, the daily job's steps, shared by the compose
  rehearsal and the daily workflow, and `scripts/rehearse_daily_job.sh`.
  A load refused because another load holds the ETL's run lock exits 3
  and is reported as "another run is active", not as a failure.
- `ks_reader`, a local stand-in for the API's read-only role created on
  Postgres's first start; the warehouse builds with `KS_READ_ROLE` so dbt
  grants it the marts.
- The `daily-pipeline` workflow: a schedule that fires at 11:23 and 15:47
  UTC (GitHub can drop a scheduled run; the job fills every missing date,
  so the second firing is safe) and a manual run with
  optional dates, inert until `LIVE_PIPELINE_ENABLED` is `true`.
- `scripts/check_db_matches_canonical.py`, which compares the frozen window
  in Postgres with the canonical files.
- `scripts/check_schema_contract.py`, which checks the API's read models
  against the ETL's migrations and marts; the `byte-identity` workflow runs
  it.
- Acceptance checks for the database, the rehearsal's rows and re-run,
  margin flags on the rehearsal's clean store-days, the API's database
  mode, `/freshness` and `/summary/*`, the portal's revalidate route, the
  freshness attributes and page cache of every page it lists to warm,
  page statuses, the marts on Postgres and the read role's access to
  them.
- Decision records 0008 to 0012 and `docs/runbook.md`.
- `docker/requirements-sim-engine.txt`; the README guard keeps it equal to
  the sim image's pins and checks the ETL's database window.
- The README guard checks that `PAGES_TO_WARM` in `scripts/daily_job.py`
  equals the pinned portal's list.
- `daily_job.py macro-check`, the daily workflow's last step: it fails the
  job when the last 3 runs that tried the macro refresh all failed
  (`MACRO_FAILURES_TO_FAIL`); one or two failures stay a warning.
- Unit tests for `scripts/daily_job.py` in `tests/` (argument parsing,
  page checks, retries, the macro check), with ruff, mypy and pytest
  settings in `pyproject.toml` and pins in `requirements-dev.txt`, and a
  `scripts` workflow that runs them.
- A `read-role-grants` one-shot service that gives `ks_reader` the
  production read role's grants once the migrations have run.
- Acceptance checks that the API's sessions belong to `ks_reader`, that
  `ks_reader` can log in and read `marts.department_summary`, that
  `/summary/departments` answers from the database after the dbt build,
  and that the warmed pages include the drilldowns.
- `api-landing`, a second API instance connected as `ks_landing_reader`, a
  role with the landing, run-log and macro grants and none on the marts,
  so every summary it answers comes from the landing tables.
- `scripts/check_mart_matches_landing.py`, which asks the API and
  `api-landing` for every `/summary/*` request and requires equal
  payloads, `served_from` `mart` and `landing`, and the expected
  data-through date; store, department and exceptions parameters come
  from the answers. `--expect-source landing` checks the state between a
  load and its build.
- A `frozen-window-checks` service that runs that check and the API's
  `export_summary_snapshots.py --check --base-url` against the portal's
  committed snapshots before the rehearsal starts.
- The daily image carries dbt, and the rehearsal builds the marts
  incrementally after the load and after the re-run of the last date,
  printing each build's duration and checking the API's source before and
  after it. The checks after a build poll for up to 90 seconds, because
  the API keeps a landing answer for 60 seconds.
- A late re-load step in the rehearsal: a date already in the marts is
  loaded again with one store's sales raised by 1000.00, the dashboard
  must show the new total from the landing tables until the next build
  and from the marts after it, and the original total must return once
  the date is restored. `scripts/rehearsal_figures.py` holds the helpers.
- Acceptance checks that every `/summary/*` endpoint, `/health` and every
  warmed summary page report `served_from` `mart`, that the read role can
  select from every mart and the landing-only role from none, that the
  marts equal the landing tables at three points, and that a
  `dbt build --full-refresh` reproduces the incrementally built marts
  table by table.
- `check_byte_identity.sh` also compares the portal's copy of the API's
  `openapi.json` with the API's.
- `check_schema_contract.py` compares the API's mart columns and types,
  numeric precision included, with the marts' enforced dbt contracts, and
  fails on a mart without one.
- The read-role grants create the `marts` schema and set default
  privileges on it for `ks_reader`.
- Decision records 0013 (dbt marts are the serving layer), 0014 (offline
  mode replays captured API responses) and 0015 (the chain is data, not
  code; accepted, not implemented), and runbook sections for
  `served_from: landing` and for dropping `marts.store_daily_sales` and
  `marts.fct_store_daily_sales` after this release's first production
  build.
- The daily workflow's job summary shows the dbt build's duration and its
  pass, warning and error counts (in `workflows.patch`).
- `scripts/setup_cloud_scheduler.sh`, which creates or updates the Cloud
  Scheduler job that dispatches the daily workflow at 10:07 UTC with
  `trigger=cloud-scheduler`, reading a fine-grained GitHub token from a
  hidden prompt; decision record 0016 and the runbook section "The daily
  trigger" (token settings, setup, how to check that GitHub received a
  dispatch, rotation, pausing).
- Each run names its trigger (`cloud-scheduler`, `github-schedule` or
  `manual`): the workflow takes a `trigger` dispatch input, the
  `daily_job.py trigger` command names it, the load passes it to the
  ETL in `KS_RUN_TRIGGER` (and as `--trigger` where `run-daily` accepts
  it), and the job summary shows it with the value the run row recorded.
- `daily_job.py build-marts`, which runs the dbt build while holding the
  ETL's run lock, waiting up to 600 s for a load that holds it; the
  workflow and the compose rehearsal build through it.
- The job summary's Portal revalidation row: re-clears, retried requests
  and the pages that came back from the fixtures.
- Acceptance checks the API's `/health` run history (`recent_runs` newest
  first, the newest with trigger `compose-rehearsal`, `on_target` a
  boolean) and that the rehearsal's trigger was recorded on the run row.

### Changed

- The ETL, API and portal pins moved to their sprint 5 commits: COPY
  loading, bounded detection history, vectorised band rules and the
  `ops.pipeline_runs.trigger` column with `--trigger`/`KS_RUN_TRIGGER`
  in the ETL; `recent_runs`, `on_target` and `target_data_through` on the
  API's `/health`; trimmed offline row fixtures in the portal. The sim pin
  and the five canonical files are unchanged.

- The sim, ETL, API and portal pins moved to the commits that add the
  database load, the daily commands, the run lock, dbt on Postgres with
  read-role grants, the detection threshold revision from 2026-01-01,
  the API's database mode, page summaries and busy-database answer, and
  the portal's cached pages, revalidate route and freshness line. The
  default sim output and the five canonical files are unchanged.
- The API runs in database mode; the canonical files are its fallback.
- The warehouse runs dbt on Postgres; its volume is gone.
- The acceptance run's frozen-window canaries filter to 2025-12-31, since
  the database holds three more days.
- The portal runs with a local-only `REVALIDATE_SECRET` and its page
  timeout; the acceptance footer check reads Live Mode.
- Decision records 0002 to 0007, the README and CONTRIBUTING describe the
  database, the daily job, the portal's cached pages and how pins are set.
- `.gitignore` ignores `.env` and `.env.*` except examples.
- The sim, ETL, API and portal pins moved to the review-fix commits:
  credential redaction in the sim's logs, the promotion schedule written
  only when it changes, `/summary/exceptions` paging and the last macro
  refresh on `/health`, and prerendered drilldowns in the portal. The
  default sim output and the five canonical files are unchanged.
- `PAGES_TO_WARM` in `scripts/daily_job.py` lists the portal's 23
  prerendered pages, the store and department drilldowns included.
- The compose api connects as `ks_reader`, now a login role with the
  production statement timeout, and is built from `services/api/Dockerfile`;
  `docker/api.Dockerfile` is removed.
- The ETL, API and portal pins moved to the serving-marts branches: the
  summaries are served from dbt marts and say which source answered, the
  portal replays the API's captured responses offline and generates its
  types from the API's OpenAPI document. The sim pin and the five
  canonical files are unchanged. The serving marts carry `source_load_id`
  and the API judges each mart's freshness by its own column, so
  `store_day` is no longer part of the API's contract or `/health`.
- The `warehouse` service runs before the API is asked for anything (once,
  over the frozen window) instead of after the rehearsal, and the
  rehearsal waits for `frozen-window-checks`. The api and `api-landing`
  share their settings through YAML anchors.
- Decision records 0004 and 0011 point to 0014 and 0013 for the parts
  they no longer describe.
- The runbook names the three macro sources and what an ERS failure
  looks like, lists the default privileges for the API's role, and says
  how to notice a schedule GitHub paused.

### Fixed

- The setup script's tests can no longer reach GitHub. On Windows a real
  curl.exe could run in place of the stand-in and send the test token to
  api.github.com. The script now takes its programs from `KS_CURL_BIN`,
  `KS_GCLOUD_BIN` and `KS_CYGPATH_BIN` (PATH by default), the tests point
  these at LF-only stand-ins and run with no curl or gcloud on PATH and
  an unroutable proxy, and they use Git Bash's own bash on Windows or
  skip with a reason.
- The dbt build's run-lock session uses TCP keepalives, and an unlock
  that fails after a good build is a warning instead of a failed run
  (the lost session's lock is already released). A failed build's own
  error is no longer replaced by a failed unlock.
- `scripts/setup_cloud_scheduler.sh` works under Git Bash on Windows:
  every file path given to curl and gcloud is converted with `cygpath -m`
  (Git for Windows' curl could not open the `/tmp` paths), a failing
  default-project lookup prints gcloud's error and suggests `--project`
  instead of ending the script silently, "could not reach
  api.github.com" names curl's exit code and error, and Git Bash's path
  conversion is left on (gcloud's bash launcher needs it to start).
- `setup_cloud_scheduler.sh --run-now` waits up to 90 s for Cloud
  Scheduler's attempt before judging it, instead of reading the status
  too early and reporting an accepted dispatch as failed; no attempt in
  that time exits 3 and says the result is not known yet.

- `scripts/setup_cloud_scheduler.sh` turns gcloud's file logging (and
  debug and HTTP output) off for every gcloud call, so the dispatch token
  is no longer written to gcloud's log folder; it checks that the
  workflow on `main` has the `trigger` input before anything else, and
  `--run-now` exits 1 when the attempt failed. The runbook says how to
  find and rotate a token an earlier version logged.
- A malformed `KS_RUN_TRIGGER` is refused before the ETL runs;
  `mark-failed` records the failure without it.

- `scripts/check_schema_contract.py` reads a column a migration adds with
  `ALTER TABLE ... ADD COLUMN` (one per statement) instead of refusing the
  statement; any other `ALTER` still fails the check.
- The daily job accepts the same trigger names as the ETL (1 to 32
  lower-case letters, digits, hyphens or underscores).

- The daily job retries no answer, 502 and 504 from the portal's
  revalidate route and from each warmed page with its backoff, instead
  of failing on the first 502 from a cold API. 503 and 401 still fail at
  once.
- `/stores/1` and `/departments/1` are checked for their freshness in the
  acceptance run, not only for status 200.
- A warmed page the portal built from its fixtures (a slow API) no
  longer fails the revalidation step after two re-reads of the same
  cached render: the job clears the portal's cache again and warms every
  page again, for at most 210 s of waits.
- A load started during the daily dbt build can no longer commit between
  two marts' watermark reads, since the build holds the loads' run lock.

## [1.1.0] - 2026-11-29

### Added

- Decision records in `docs/decisions`, with an index, covering the seeded
  simulator, files as the interface between services, the fixtures bundled
  in the API, the portal's two modes, how detection thresholds are derived,
  the repository layout and the one-shot batch run.
- Screenshot slots for the portal's pages in the README, including a
  detection quality view, and links to the decision records. The image files
  are replaced separately from the README text, so a screenshot may not show
  the current page.
- `CHANGELOG.md`, `CONTRIBUTING.md` and a pull request template.
- A `sim-engine-holdout` service that runs the simulator a second time at
  seed 43 over the same window, into its own `sim-output-seed43` volume.
- A `warehouse` service with its own image (`docker/warehouse.Dockerfile`)
  that runs the ETL's dbt project on DuckDB over the canonical files after
  the ETL succeeds and writes the database file to a `warehouse` volume.
  The API and the portal do not depend on it.
- Acceptance checks for the holdout block of the API's detection report
  (seed 43, 313 of 313 injected store-days caught, no false positives) and
  for the warehouse build's exit code, with dbt's pass count printed.
- The README guard checks that the holdout sim run uses the sim's default
  window.

### Changed

- The simulation engine, ETL, API and portal pins moved to the commits that
  add the holdout evaluation, the dbt warehouse, the holdout fields in the
  API and the holdout display in the portal. The API pin also brings the
  PostgreSQL integration tests and type checking, and the portal pin the
  documentation corrections. The default seed-42 simulation output and the
  four canonical parquet files are unchanged.
- `scripts/acceptance.sh` no longer looks for "Fallback" in the portal's
  home page. It fails if the portal's `/api/health`, `/api/dashboard-summary`,
  `/api/anomalies` or `/api/store-metrics` response carries
  `X-Data-Source: fallback`.
- The ETL runs with `--training-seed 42` and the seed-43 holdout tree, so
  the `detection_quality.json` it writes includes the `holdout` block and
  matches the copy the API bundles.
- The README and decision records 0002, 0005 and 0007 describe the
  holdout run and the warehouse step.

## [1.0.0] - 2026-11-29

### Added

- A compose stack that builds the simulation engine, the ETL, the API and
  the portal from submodules under `services/`, runs the two batch services
  once in order, and serves the portal on port 3000 and the API on port 8000.
- Dockerfiles in `docker/` for the four services. The Python images use
  Python 3.12 with pinned libraries, the portal image uses Node 22, and
  every container runs as a non-root user.
- `scripts/acceptance.sh`, which starts the stack from empty volumes and
  checks that `/health` reports mode `live` and that the 2025 net sales, the
  flag count and the store-day count match the README, through both the API
  and the portal.
- `scripts/check_byte_identity.sh`, which checks that the API's bundled
  fixtures equal the ETL's five canonical files.
- `scripts/check_platform_readme.py`, which checks the README's rule names,
  counts, simulation window, API paths and about-page links against the
  pinned services.
- Workflows for the acceptance run, the byte-identity check and the README
  guard. The first two skip changes that touch only Markdown or `docs/`.

### Changed

- The five canonical files are served live from a shared volume, and the
  API runs without the macro database.
- The simulation runs the two-year window (2024-01-01 to 2025-12-31, seed 42)
  in one backfill.
- The ETL publishes its five files from a staging folder only after every
  step has passed.
