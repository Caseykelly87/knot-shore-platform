# 0009. The daily pipeline: one transform path, landing tables and gap-fill

Supersedes the "no scheduler" part of [0007](0007-one-shot-batch-regeneration.md) for the live system. The compose stack still runs once per `up`.

Later: [0020](0020-landing-keys-without-a-department-natural-key.md) adds unique keys to the landing tables. Department rows still keep their duplicates and have no natural key; the "no natural-key uniqueness" sentence below no longer holds for store rows, flags and row positions.

Status: in operation since 2026-12-02.

## Context

The live portal shows one more simulated business day each day. The two-year window (2024-01-01 to 2025-12-31, seed 42) stays frozen as the reference for tests, fixtures and the holdout. A daily load can fail, run late or run twice, and the macro series come from outside APIs that can be down.

## Decision

- **One transform path.** The database load is a second sink on the ETL's existing ingest, validation and detection code (`services/etl/src/grocery_load.py`). The canonical parquet files are the batch export of the same code. The acceptance run checks that the database slice for the frozen window equals the canonical files to the bit (`scripts/check_db_matches_canonical.py`).
- **Landing tables keep duplicates.** The sim injects exact duplicate department rows on purpose, so `grocery.*` has no natural-key uniqueness. Rows carry `load_id` (the run that wrote them) and `line_no` (position within the date). Loading a date deletes that date's rows and inserts the new ones in one transaction, so a re-run replaces instead of adding. Staging models drop the duplicates.
- **Gap-fill.** Each run loads every missing date from the day after the last loaded one through yesterday in America/Chicago, one transaction per date, stopping at the first failure. A manual run takes a start and end date and re-loads that range.
- **Where it runs.** `.github/workflows/daily-pipeline.yml` in this repository runs the pinned sim and ETL. Its steps live in `scripts/daily_job.py`, which the compose `daily` service also runs, so the acceptance test exercises the job's own code. A concurrency group stops two runs overlapping.
- **Non-blocking macro refresh.** After the grocery load the ETL runs the FRED and BLS refresh and records `succeeded` or `failed` in `ops.pipeline_runs.macro_status`. A macro failure does not fail the job.
- **Failures are recorded.** Any failed step leaves the job's run rows `failed`, or adds one if the job failed before loading, so `/freshness` shows it.
- **The portal follows the database.** After the run row is final and dbt has rebuilt the marts, the job wakes the API, asks the portal to clear its cached pages ([0004](0004-two-portal-modes.md)), requests each page the portal lists to warm, and fails unless the API's `/freshness` and every one of those pages show the database and the new date.

## Consequences

- A missed day is caught up by the next run with no manual step.
- Re-loading a date inside the loaded window does not re-run detection for later dates; that matters only if the re-loaded values differ.
- The ETL takes a session lock for each load, so a second load started meanwhile exits at once; `daily_job.py` reports that as "another run is active" (exit 3) and the job loads nothing without failing. A load that dies closes its own row, or the next load closes it as abandoned.
- Thresholds fitted on one period drift as the simulated economy moves; [0012](0012-dated-threshold-revision.md) records the revision from 2026-01-01 and how the drift was noticed.
- The job's success depends on four services; each step names which one failed.

## Status notes

- The macro refresh covers FRED, BLS and the USDA ERS Food Price Outlook. A failure is still recorded and does not stop the load, but when the last 3 runs that tried the refresh all failed (`MACRO_FAILURES_TO_FAIL` in `scripts/daily_job.py`), a last step fails the job after the portal's pages are refreshed, without marking the run rows failed. The runbook covers what each source's failure looks like.
- The revalidate call and each warmed page wait out no answer, 502 and 504 with the job's backoff, since a cold API makes the portal answer 502. A 503 (revalidation switched off) or 401 (wrong token) still fails at once.
- The workflow is dispatched at 10:07 UTC by a Cloud Scheduler job ([0016](0016-cloud-scheduler-dispatches-the-daily-run.md)), with GitHub's own cron at 11:23 UTC as the backup, since GitHub starts scheduled workflows on a best-effort basis and can start one late or drop it. Gap-fill and the concurrency group make the extra run safe: after a successful run a later one loads nothing, and when the API already serves its target date, the run before it succeeded and every mart is current, it skips the dbt build and the warm-up and only checks the pages. The macro refresh runs on every run, so the 3-run failure streak spans about a day.
- The pages the job warms include every store and department drilldown the API lists, read at run time (23 pages for the reference chain, 39 on the knot-shore frozen window, 49 with all 34 knot-shore stores), the first alone and then four at a time.
