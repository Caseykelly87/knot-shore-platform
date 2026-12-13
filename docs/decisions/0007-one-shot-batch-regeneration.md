# 0007. One-shot batch regeneration in the compose stack

Partly superseded: the live system has a daily schedule ([0009](0009-daily-pipeline-design.md)), and the warehouse runs on Postgres ([0011](0011-dbt-on-postgres.md)). This record covers the compose stack. Changed since: the warehouse build is no longer outside the chain of one-shot services. The `frozen-window-checks` service waits for it to exit 0, and the daily rehearsal waits for `frozen-window-checks` (`compose.yml`), so a failed dbt build stops the rehearsal; the API and the portal keep serving.

## Context

The compose stack exists to rebuild the whole platform from nothing on one machine and prove the pieces fit. The frozen window, 2024-01-01 to 2025-12-31, is fixed, so the stack has no new day to wait for, and a scheduler inside it would be one more service to run for a single pass.

## Decision

The stack runs once per `docker compose up`. The two simulator runs (seed 42, and seed 43 for the detection holdout), the ETL, the daily rehearsal and the warehouse are one-shot services that exit when they finish. Each starts only after its upstream exited successfully, using `depends_on` with `service_completed_successfully` in `compose.yml`. The ETL also waits for Postgres to be healthy, and the API waits for the ETL. The portal and the daily rehearsal wait for the API to be healthy (`service_healthy`), because the API keeps running instead of exiting. Each simulator run writes the whole window in one `backfill`. The ETL builds all five canonical files in a staging folder and publishes them only if every step passed, then loads the window into Postgres. The daily rehearsal runs the daily job's steps (`scripts/daily_job.py`) for three dates after the window, the same steps the scheduled workflow runs. The warehouse runs `dbt build` over the frozen window, `frozen-window-checks` compares the marts with the landing tables after it, and the daily rehearsal starts only once that check exited 0.

The simulator skips any date whose folder already exists (`services/sim-engine/src/knot_shore/cli.py`). Rerunning against old volumes therefore keeps the old data, and `docker compose down -v` is the way to regenerate.

## Consequences

- There is nothing to operate locally: no scheduler, queue or retry policy.
- A failed ETL run leaves the previous canonical files in place, because publishing happens after every step passed.
- This is start ordering, not orchestration. There are no retries, no partial reruns and no alerting, and a failure in a simulator run, the ETL, the warehouse build or the daily rehearsal stops the one-shot chain. The API and the portal keep serving what they have, and `scripts/acceptance.sh` reports which service exited with what.
- Changing the seed or the window means deleting the volumes, the database volume included. That is easy to forget, so the README and `scripts/acceptance.sh` both say so, and the script starts with `down -v`.
