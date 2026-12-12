# 0010. The sim stays on its bundled economic fixture

Changed since: the simulator no longer has a database source. From sim commit b22b032 (to be pinned here once merged), realism always comes from the bundled fixture, and a set `KNOT_SHORE_DB_URL` is ignored with a log line, so the choice below is now the only behaviour rather than a setting this repository holds. The platform still removes the variable from the sim's environment, which is harmless on both sides of that change.

## Context

The simulation engine's realism layer scales sales with eleven economic series. It reads them from a database when `KNOT_SHORE_DB_URL` is set and the database has all eleven, and from a fixture bundled with the package otherwise (`services/sim-engine/src/knot_shore/realism.py`). The live system also loads current FRED and BLS series into Postgres for the API's macro endpoints, so the sim could read them.

## Decision

The daily job runs the sim on the bundled fixture. `scripts/daily_job.py` removes `KNOT_SHORE_DB_URL` from the sim's environment, and nothing in this repository sets it. The live macro data is loaded and served, but it does not feed the sim.

## Consequences

- A business date's data depends only on the seed, the date and the pinned sim code. `run --date D` writes the same files on any day, in any folder, so a re-run or a backfill reproduces what was loaded before (the sim's `tests/test_daily_caller.py` covers this).
- A failed or late macro refresh cannot change grocery numbers, which is what lets the macro refresh be non-blocking ([0009](0009-daily-pipeline-design.md)).
- A revision to a published FRED or BLS figure cannot rewrite history in the grocery tables.
- The grocery data does not react to real economic news. The fixture holds monthly observations to 2026-04 (consumer sentiment to 2026-03), and the sim reuses the last value for every later month, so the economic effect on sales is flat after that. For a portfolio pipeline that is the right trade; for a forecast it would not be.
- The simulator's calendar ends at 2030-12-31 (`CALENDAR_END` in `services/sim-engine/src/knot_shore/config.py`), so the daily job can generate dates only through then; `daily_job.py generate` refuses a later date by name. Running past it needs a longer calendar in the simulator.
