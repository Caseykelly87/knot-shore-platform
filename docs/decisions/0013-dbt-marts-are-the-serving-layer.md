# 0013. dbt marts are the serving layer

Supersedes the parts of [0011](0011-dbt-on-postgres.md) that say the API reads one mart and that nothing waits for the build. Changed since: a mart's currency is read from `marts.mart_builds`, one row per mart that each dbt build writes with the landing load it read, not from a `source_load_id` column on every row (`services/etl/warehouse/macros/incremental_dates.sql`). The rule in the fourth bullet below is otherwise the same: a mart is current when that load is the newest in `grocery.store_daily_metrics`.

## Context

The same business aggregates existed three times: in the portal's TypeScript shapers, in the API's Python (`app/services/summaries.py`) and in dbt marts. Parity tests held the three together, which meant a change to one figure was a change in three places and a failing test told me only that two of them had drifted. The API computed the aggregates per request, so a change to the arithmetic was also a change to the code that serves traffic.

## Decision

Each aggregate has one definition, in SQL, in the ETL's dbt project (`services/etl/warehouse/models/marts/`), and every `/summary/*` endpoint reads it with one statement.

- **Finished figures in the marts.** Money is rounded to two decimals and ratios to six, once, on the exact decimal value, half away from zero, and stored as `double precision`. The API maps columns to response fields and does no arithmetic on them. The API's own landing-table and file paths use the same exact-decimal rule, so all three paths give the same figures.
- **Two kinds of mart.** `store_day`, `department_day` and `exception_list` have the grain of the data and are incremental: a build finds the dates written by a load newer than the newest `load_id` in the mart, deletes them and inserts them again. `dashboard_summary`, `store_summary` and `department_summary` hold what the pages show, in rows told apart by a section column, and are rebuilt in full each build because they are small. `/summary/exceptions` takes a date range and a page, so it reads the daily-grain `exception_list`.
- **Contracts and exposures.** Every mart has an enforced dbt contract (`scripts/check_schema_contract.py` compares the API's declared columns and types with it), and `models/exposures.yml` names the API endpoints that read the serving marts.
- **The API says where an answer came from.** Each summary response and `/health` carry `served_from`: `mart`, `landing` or `fixture`. The order is mart, then the same figures computed from the landing tables, then the bundled files when the database is unreachable. Each serving mart carries `source_load_id`, the `load_id` of the landing rows it was built from, and counts as current when its smallest and largest `source_load_id` equal the newest `load_id` in `grocery.store_daily_metrics`, so a date loaded again after the last build is noticed whichever mart is read. The API keeps a landing answer for 60 seconds (a constant, not an environment setting), so the first requests after a build can still say `landing` for up to a minute; the platform's checks poll for the switch with a bounded wait instead of sleeping.
- **The platform proves it.** The stack runs the API twice, once as the read-only role and once as a role that can read the landing tables and no mart, and `scripts/check_mart_matches_landing.py` compares their answers for every summary request: before the daily rehearsal, after each incremental build of it, and at the end. Acceptance also checks that every summary and every warmed page reports `served_from` `mart`, and that `dbt build --full-refresh` reproduces the incrementally built marts table by table.

## Consequences

- A figure is defined once and tested once in SQL. The API and the portal stop owning arithmetic, and a change to a rule is a change to a model and its tests.
- The marts must be built after every load. Between a load and its build the API answers from the landing tables (`served_from: landing`), which is correct and slower; the daily job builds straight after the load. [The runbook](../runbook.md) says what to do when it persists.
- The serving marts are wide tables with columns that are null outside their section. That is the price of one filtered select per endpoint.
- Rebuilding the serving marts and the data tests cost a few seconds at two years of data (the rehearsal prints the duration of each build). The daily-grain marts grow with the days loaded, not with the history; the serving marts and the test that compares each incremental mart with its full definition still grow with the history.
- A date deleted from the landing tables is not noticed by an incremental build. Nothing in the pipeline deletes a date without loading it again; `--full-refresh` repairs it.
- dbt does not drop a model it no longer has. `marts.store_daily_sales` and `marts.fct_store_daily_sales` are replaced by `store_day` and stay in a database that had them until they are dropped by hand ([the runbook](../runbook.md#releases-that-change-the-marts)).
- The API must work before the first build creates a mart, so it keeps the landing queries as a fallback and as the oracle its tests compare the marts with.
