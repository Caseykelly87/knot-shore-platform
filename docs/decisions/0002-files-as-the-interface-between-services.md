# 0002. Files as the interface between the sim and the ETL

Partly superseded: the API and the warehouse read Postgres ([0009](0009-daily-pipeline-design.md), [0011](0011-dbt-on-postgres.md)). Files remain the interface from the simulator to the ETL, and the canonical files remain the batch export and the API's fixtures.

## Context

The simulator and the ETL are separate programs in separate repositories. They need a handoff that either side can test without the other, that a person can open and inspect, and that does not require the simulator to know anything about a database.

## Decision

The simulator hands data to the ETL as files, and each handoff has one writer.

- The simulator writes daily folders of CSV (`store_summary.csv`, `department_sales.csv`, `anomaly_log.csv`) and nothing else. Its output module is the only code in it that touches the filesystem (`services/sim-engine/src/knot_shore/output.py`).
- The ETL reads those CSVs and validates them (`services/etl/src/sim_ingest.py`). From the same validated rows it writes the five canonical files (four parquet files and one JSON report) and loads the Postgres landing tables.
- The API serves the landing tables, and falls back to the canonical files when the database is not available ([0003](0003-canonical-files-as-api-fixtures.md)).

In `compose.yml` the file handoffs are named volumes: `sim-output` and `sim-output-seed43` (one per simulator run) and `canonical`. The ETL writes the canonical files into a staging folder and moves them into place with `os.replace`, so a reader never sees a half-written file (`services/etl/src/atomic_io.py`).

## Consequences

- The sim-to-ETL contract is visible: a column name or a file name. Each side has tests that pin it, such as `services/etl/tests/test_sim_engine_contract.py`.
- Any load can be replayed by hand from the folder the simulator left behind.
- The simulator needs no database and no credentials, which keeps the daily job's sim step simple ([0010](0010-sim-on-bundled-economic-fixture.md)).
- There is no schema enforcement on the files themselves. Drift is caught by validation code and contract tests.
