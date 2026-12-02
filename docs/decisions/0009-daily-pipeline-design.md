# 0009. The daily pipeline: one transform path, landing tables and gap-fill

Supersedes the "no scheduler" part of [0007](0007-one-shot-batch-regeneration.md) for the live system. The compose stack still runs once per `up`.

## Context

The live portal shows one more simulated business day each day. The two-year window (2024-01-01 to 2025-12-31, seed 42) stays frozen as the reference for tests, fixtures and the holdout. A daily load can fail, run late or run twice, and the macro series come from outside APIs that can be down.

## Decision

- **One transform path.** The database load is a second sink on the ETL's existing ingest, validation and detection code (`services/etl/src/grocery_load.py`). The canonical parquet files are the batch export of the same code. The acceptance run checks that the database slice for the frozen window equals the canonical files to the bit (`scripts/check_db_matches_canonical.py`).
- **Landing tables keep duplicates.** The sim injects exact duplicate department rows on purpose, so `grocery.*` has no natural-key uniqueness. Rows carry `load_id` (the run that wrote them) and `line_no` (position within the date). Loading a date deletes that date's rows and inserts the new ones in one transaction, so a re-run replaces instead of adding. Staging models drop the duplicates.
- **Gap-fill.** Each run loads every missing date from the day after the last loaded one through yesterday in America/Chicago, one transaction per date, stopping at the first failure. A manual run takes a start and end date and re-loads that range.
- **Where it runs.** `.github/workflows/daily-pipeline.yml` in this repository runs the pinned sim and ETL. Its steps live in `scripts/daily_job.py`, which the compose `daily` service also runs, so the acceptance test exercises the job's own code. A concurrency group stops two runs overlapping.
- **Non-blocking macro refresh.** After the grocery load the ETL runs the FRED and BLS refresh and records `succeeded` or `failed` in `ops.pipeline_runs.macro_status`. A macro failure does not fail the job.
- **Failures are recorded.** Any failed step leaves the job's run rows `failed`, or adds one if the job failed before loading, so `/freshness` shows it.

## Consequences

- A missed day is caught up by the next run with no manual step.
- Re-loading a date inside the loaded window does not re-run detection for later dates; that matters only if the re-loaded values differ.
- The thresholds were fitted on 2024 and 2025. On 2026-01-01 to 2026-01-03 the rehearsal flags 8 store-days a day on `gross_margin_band`, because the sim's department 7 margin sits just under the band from 2026. Live exception counts will grow by about that much a day until the band or the sim's cost model changes.
- The job's success depends on four services; each step names which one failed.
