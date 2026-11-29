# 0007. One-shot batch regeneration, no scheduler

## Context

The data is simulated for a fixed window, 2024-01-01 to 2025-12-31, so there is no new day arriving that a schedule would need to pick up. A scheduler would add a service to run and monitor for a pipeline that has nothing to do after its first pass.

## Decision

The pipeline runs once per `docker compose up`. The simulator and the ETL are one-shot services that exit when they finish, and the API and portal start only after their upstream exited successfully, using `depends_on` with `service_completed_successfully` in `compose.yml`. The simulator writes the whole window in one `backfill`. The ETL builds all five files in a staging folder and publishes them only if every step passed.

The simulator skips any date whose folder already exists (`services/sim-engine/src/knot_shore/cli.py`). Rerunning against an old volume therefore keeps the old data, and `docker compose down -v` is the way to regenerate.

## Consequences

- There is nothing to operate: no scheduler, queue or retry policy.
- A failed run leaves the previous canonical files in place, because publishing happens last.
- This is start ordering, not orchestration. There are no retries, no partial reruns and no alerting, and a failure in one stage stops the stack.
- Changing the seed or the window means deleting the volumes. That is easy to forget, so the README and `scripts/acceptance.sh` both say so, and the script starts with `down -v`.
- If the data ever needed to grow day by day, the simulator already supports a single-day `run`. The missing part would be something to invoke it, and a scheduler would be added then.
