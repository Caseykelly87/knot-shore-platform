# 0002. Files as the interface between services

## Context

The platform runs six compose services built from four repositories. The usual way to connect a producer and a consumer is a shared database. For a dataset of 5,848 store-days, that would add a server to run, a schema to migrate and a credential to manage, and it would hide the contract between the services inside a connection string.

## Decision

Services hand data to each other as files, and each handoff has one writer. A handoff has one reader, except the canonical files, which the API and the warehouse both read.

- The simulator writes daily folders of CSV (`store_summary.csv`, `department_sales.csv`, `anomaly_log.csv`) and nothing else. Its output module is the only code in it that touches the filesystem (`services/sim-engine/src/knot_shore/output.py`).
- The ETL reads those CSVs, validates them (`services/etl/src/sim_ingest.py`) and writes five canonical files: four parquet files and one JSON report.
- The API reads those five files with pandas (`services/api/app/services/grocery.py`).
- The warehouse service reads the same five files in place with DuckDB, through dbt sources (`services/etl/warehouse/models/staging/_sources.yml`), and writes its own database file to a separate volume.

In `compose.yml` the handoffs are named volumes: `sim-output` and `sim-output-seed43` (one per simulator run), `canonical` and `warehouse`. The ETL writes into a staging folder and moves the files into place with `os.replace`, so a reader never sees a half-written file (`services/etl/src/atomic_io.py`).

## Consequences

- The contract is visible: a column name or a file name. Each side has tests that pin it, such as `services/etl/tests/test_sim_engine_contract.py`.
- Any step can be run, inspected and replayed by hand from the files it left behind.
- No service needs a database to run the grocery pipeline. The API's macro database is optional and not part of this platform.
- There is no query layer. The API loads whole files into memory and filters in pandas, which is fine at this size and would not be at ten thousand times this size.
- There is no schema enforcement at the storage layer. Drift is caught by validation code and contract tests, not by the storage layer.
- Concurrent writers and incremental updates are not handled. The pipeline is one writer, rerun in full.
