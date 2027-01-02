# 0020. Unique keys on the landing tables, and none on department rows

Status: accepted; the ETL's revision 0009, applied by the daily job's `migrate` step from the first run after this pin. Replaces the "no natural-key uniqueness" sentence of [0009](0009-daily-pipeline-design.md); the rest of 0009 still holds.

## Context

The three daily landing tables (`grocery.store_daily_metrics`, `grocery.department_daily_metrics`, `grocery.anomaly_flags`) had no unique key. A load deletes a date's rows and copies the new ones in, in one transaction under an advisory lock, so a date should never be held twice, but only the loader made sure of it. A second copy of a date would double every figure built from it.

The simulator injects exact duplicate department rows on purpose (its `duplicate_row` anomaly, about one in ten injections), and detection is measured on finding them: `department_coverage` flags the store-day. The live database held 135 such pairs on Dec 31, 2026, all exact copies. The API's department row endpoint returns rows as they landed and reports how many are duplicates; staging (`stg_department_daily_metrics`) keeps one copy and tests `(sales_date, store_id, department_id)` for uniqueness.

`line_no` is each row's place within its date in the order the batch transform writes it, and the API pages rows by `date` and `line_no`.

## Decision

- **Store rows:** unique `(date, store_id)`.
- **Flags:** unique `(date, store_id, rule_id)`, the same key triage uses for a flag.
- **All three daily tables:** unique `(date, line_no)`. A date written twice repeats its line numbers and is refused, in the department table as well, and the row order the API pages by is unique.
- **Department rows get no natural key.** Landing keeps rows exactly as the source sent them, injected duplicates included. Making `(date, store_id, department_id)` unique would mean either dropping the second copy at load, which hides from the landing table and the API the very thing detection is measured on, or adding a column that numbers the copies, which costs a backfill of every row, a schema change for the BigQuery copy and a full export, to guard against a case the other keys and the staging test already catch.
- **The revision repairs nothing.** It creates the indexes and deletes no row. A duplicate in place makes the upgrade fail, naming the key, and roll back; reloading that date replaces its rows.

## Consequences

- A date loaded twice now fails in the database, not only in review. On Dec 31, 2026 the live database had no duplicate on any of the new keys.
- A same-key department pair with different values still lands. It is caught after landing: `department_coverage` flags the store-day and the staging uniqueness test fails the dbt build, so the marts are not rebuilt from it.
- The indexes add about 7 MB on the live database and are built in seconds during `migrate`, when nothing else writes. The existing `(date)` and `(store_id, date)` indexes stay.
- Keyset paging of the row endpoints, when built, can order by `(date, line_no)` without a tie breaker.
