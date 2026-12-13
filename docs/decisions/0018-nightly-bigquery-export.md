# 0018. Copy the database to BigQuery each night for analysis

Status: accepted; built, and off until the owner completes the one-time setup in [docs/bigquery.md](../bigquery.md). Builds on the daily job in [0009](0009-daily-pipeline-design.md), the free-tier hosting in [0008](0008-hosting-on-free-tiers.md) and the serving marts in [0013](0013-dbt-marts-are-the-serving-layer.md).

## Context

Same-store sales, and an analysis of where the chain's growth comes from, need a year-on-year comparison over every store-day and department-day. That work is analysis, not serving: nothing the API or the portal shows needs it. The serving database is a Neon Free plan project with a 5 GB monthly transfer limit and a small compute that scales to zero, and the marts on it are what the API reads.

The owner's Google Cloud project already runs the API, with a workload identity pool that lets GitHub Actions sign in without a key, a daily query quota and a $3 monthly budget alert.

## Decision

After each successful production load, a separate job in the daily workflow copies the landing tables and marts to BigQuery and builds the same-store sales models there:

- **Postgres stays the serving database.** The dbt marts stay on Postgres; BigQuery holds a copy and the analysis tables built from it. Nothing reads BigQuery at request time.
- **The export can never fail or hold up the daily run.** It is its own job with `continue-on-error`, after `load`, and the alert job does not wait for it. It is off until the repository variable `BQ_EXPORT_ENABLED` is `true`, and runs only for the production target.
- **Batch loads only.** Each table is read in one read-only, repeatable-read transaction, written as Parquet with a fixed schema and loaded from the local file with a load job, which is free. No streaming inserts, no Storage Write API, no Cloud Storage bucket. The export itself runs no query: row counts come from table metadata.
- **Changed months, with a weekly full copy.** The six daily tables are partitioned by month. A night replaces the current and previous month and every month holding a row with a `load_id` newer than the last one exported, read from the export's own log in `ks_meta.export_runs`. Every Sunday (UTC) each table is copied whole once. A row count that differs after a monthly copy triggers a whole copy of that table at once.
- **The models are dbt, with a byte cap on every query.** The project in `bigquery/` uses dbt-bigquery, whose profile setting `maximum_bytes_billed` is sent with every query job (200,000,000 bytes for the nightly build, 1,000,000,000 for work by hand), so a query that would bill more fails before running. The same models are tested on DuckDB in CI from a hand-worked fixture.
- **Keyless sign-in, scoped to one job.** A new OIDC provider in the existing workload identity pool accepts only this repository's `daily-pipeline.yml` on `main` in the GitHub environment `bigquery`, and maps to a new service account with BigQuery Job User on the project and Data Editor on the four datasets only. The API's provider and service account are not shared.
- **A read-only Postgres role.** The export logs in as `ks_export`, a member of the API's read role `ks_reader` with read-only transactions by default and a 120-second statement limit. It has its own password in its own GitHub environment.
- **Costs are bounded by quotas, not only by the caps.** The owner's existing daily project query quota and $3 budget alert stay; a per-user quota of 5 GiB a day is added. US multi-region, on-demand pricing, no reservations or editions.
- **Failures open an issue after three in a row.** A failed table keeps its old copy and is retried the next night; after three failed exports in a row the job opens or updates the issue "BigQuery export failing", and the next success closes it.

## Consequences

- Storage is about 50 MB today and about 186 MB with 34 stores in 2030, under 2% of the 10 GiB free tier.
- A nightly dbt build is billed about 260 MB, most of it the 10 MB minimum per table referenced. The daily run executes twice on most days (Cloud Scheduler, then the backup cron), and the export runs after both, so the build is billed at most about 16 GB a month, about 1.5% of the 1 TiB free tier. The second run of the day copies only the changed months, also on Sunday.
- Neon transfer for the export is about 0.22 GB a month now (about 3.5 MB on 27 nights and 31 MB on four Sundays) and about 0.48 GB in 2030, against the Free plan's 5 GB. With today's other transfer of about 0.9 GB, the project uses about a fifth of the limit.
- BigQuery has no project-wide default for maximum bytes billed. Queries typed in the console or with `bq` are capped only by the two daily quotas unless the person running them sets a cap. The budget alert only sends mail; it does not stop spending.
- A new table or column in the ETL fails that table's export until `scripts/bq_tables.py` is updated, by design: the copy never guesses a schema.
- `marts.mart_builds` and the `ops` schema are not copied.
- The analysis is only as real as the simulator: stores open at full volume with no ramp-up, and the simulator does not read live CPI after April 2026 ([0010](0010-sim-on-bundled-economic-fixture.md)). [The analysis page](../analysis/same-store-sales.md) states both.
- Same-store rules for closed or remodelled stores are written into the models but untested, because no store has closed. A 53-week fiscal year will need a stated rule for the 364-day lag when the calendar first has one.
