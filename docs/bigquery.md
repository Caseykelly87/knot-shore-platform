# BigQuery export

After each successful production load, the daily workflow's `export`
job (shown as "Export to BigQuery") copies the landing tables and marts
from Neon to BigQuery and builds the same-store sales models in
`bigquery/` from that copy. Postgres stays the serving database, the dbt
marts stay on Postgres, and nothing the API or the portal reads comes
from BigQuery. The reasons are in
[decision 0018](decisions/0018-nightly-bigquery-export.md); the
written analysis is [Same-store sales](analysis/same-store-sales.md).

The job is off until the repository variable `BQ_EXPORT_ENABLED` is
`true`, and it never fails the daily run.

## What it does

1. `scripts/export_bigquery.py export` opens one read-only `REPEATABLE
   READ` transaction as the `ks_export` role, so every table comes from
   the same snapshot.
2. For each of the 21 tables in `scripts/bq_tables.py` it checks the
   table's columns against the database, reads the rows, writes a
   Parquet file with the schema `bq_tables.py` gives, and loads it with a
   BigQuery batch load job. Load jobs from a local file are free. There
   is no Cloud Storage bucket and no streaming insert, and the export
   runs no query.
3. Small tables are replaced whole every night. The six daily tables are
   partitioned by month: a night replaces the current month, the
   previous month and every month holding a row with a `load_id` newer
   than the last one exported for that table. On Sunday (UTC), on a
   table's first export, when more than six months changed, or when load
   ids went back, the whole table is replaced. A second run on the same
   Sunday (the backup cron) does not copy a table whole again.
4. After each table it compares `count(*)` in Postgres with the row count
   in BigQuery's table metadata (free). If they differ after a monthly
   copy, the table is copied whole at once; if they still differ, the
   table is marked failed.
5. It appends one row per table to `ks_meta.export_runs` (night, table,
   mode, months, rows read, rows in BigQuery, highest `load_id`, status,
   error). The next night reads its watermarks from there.
6. If every table loaded, `dbt build --target prod` builds and tests the
   models in `bigquery/` into `ks_analytics`. Every query dbt sends
   carries `maximum_bytes_billed` from `bigquery/profiles.yml`
   (200,000,000 bytes), so a query that would bill more fails before it
   runs and costs nothing.
7. The job summary lists each table's result. A failed table does not
   stop the others; the step then exits 1 and the job shows red while the
   run stays green. After 3 failed exports in a row the job opens the
   issue "BigQuery export failing" (or comments on it), and the next
   successful export closes it.

| Dataset | Tables |
|---|---|
| `ks_landing` | `department_daily_metrics`, `store_daily_metrics`, `anomaly_flags`, `dim_stores`, `promotions`, `fact_economic_observations`, `dim_series` |
| `ks_marts` | `department_day`, `store_day`, `exception_list`, `store_summary`, `department_summary`, `dashboard_summary`, `fct_anomaly_summary`, `fct_department_margin_by_fiscal_period`, `dim_fiscal_date`, `dim_store`, `mart_inflation`, `mart_labor_market`, `mart_gdp`, `mart_economic_summary` |
| `ks_analytics` | the dbt models: `comp_store_day`, `comp_department_day`, `sss_by_fiscal_period`, `sss_by_fiscal_year`, `sss_by_department_period`, `comp_vs_food_cpi_by_month`, `new_store_first_weeks`, and two staging tables |
| `ks_meta` | `export_runs` |

`marts.mart_builds` (dbt bookkeeping) and the `ops` schema are not
copied.

## Limits and cost

| Limit | Value | Where it is set |
|---|---|---|
| Bytes billed per dbt query, nightly build | 200,000,000 | `bigquery/profiles.yml`, target `prod` |
| Bytes billed per dbt query, by hand | 1,000,000,000 | `bigquery/profiles.yml`, target `adhoc` |
| Query usage per day, project | the custom quota already set | Google Cloud console, Quotas |
| Query usage per day, per user and service account | 5 GiB | Google Cloud console, Quotas |
| Budget alert | the existing $3 monthly budget | Google Cloud console, Billing |

BigQuery has no project default for maximum bytes billed: a query typed
in the console or with `bq` has no cap unless you set one (console: More,
Query settings, Advanced options, Maximum bytes billed; `bq query
--maximum_bytes_billed=1000000000`). The two quotas are the backstop.

The free tier is 10 GiB of storage and 1 TiB of queries a month. The
copy is about 50 MB today and about 186 MB with 34 stores in 2030. A
nightly build is billed about 260 MB (most queries reach the 10 MB
minimum per table), so with the backup run building again on most days
a month is at most about 16 GB, under 2% of the free query tier. The
arithmetic is in decision 0018.

## One-time setup

The owner does every step here, in the consoles. Nothing in it runs
from this repository. Replace `<project-id>`, `<project-number>`,
`<pool>` and `<owner>`: the project id and number are on the Google
Cloud console's Welcome page, `<pool>` is the workload identity pool the
API's deploy uses (economic-data-api `docs/deploy.md`, step 4), and
`<owner>` is the GitHub account that owns this repository.

### Google Cloud console, project `<project-id>`

1. APIs and services, Enabled APIs and services: check that BigQuery
   API and IAM Service Account Credentials API are listed. If one is
   missing, open Library, search for it and click Enable.
2. Find this repository's numeric id: in a terminal signed in to GitHub,
   `gh api repos/<owner>/knot-shore-platform --jq .id`.
3. IAM and admin, Workload Identity Federation, open `<pool>`, Add
   provider:
   - Provider: OpenID Connect (OIDC). Name `github-platform`, provider
     ID `github-platform`.
   - Issuer (URL): `https://token.actions.githubusercontent.com`.
     Audiences: Default audience.
   - Attribute mapping: `google.subject` = `assertion.sub`,
     `attribute.repository` = `assertion.repository`,
     `attribute.repository_id` = `assertion.repository_id`,
     `attribute.ref` = `assertion.ref`,
     `attribute.environment` = `assertion.environment`,
     `attribute.job_workflow_ref` = `assertion.job_workflow_ref`.
   - Attribute condition, on one line, with the id from step 2:
     `assertion.repository_id == '<repository-id>' && assertion.ref == 'refs/heads/main' && assertion.environment == 'bigquery' && assertion.job_workflow_ref == '<owner>/knot-shore-platform/.github/workflows/daily-pipeline.yml@refs/heads/main'`
   - Save. The API's own provider in the same pool is not changed.
4. IAM and admin, Service accounts, Create service account: name
   `bq-export`, ID `bq-export`, description "Nightly BigQuery export
   from knot-shore-platform". Skip the optional role and user steps and
   click Done.
5. Open `bq-export@<project-id>.iam.gserviceaccount.com`, Principals
   with access, Grant access:
   - New principal:
     `principalSet://iam.googleapis.com/projects/<project-number>/locations/global/workloadIdentityPools/<pool>/attribute.repository/<owner>/knot-shore-platform`
   - Role: Workload Identity User. Save.
6. IAM and admin, IAM, Grant access: principal
   `bq-export@<project-id>.iam.gserviceaccount.com`, role BigQuery Job
   User. Save. This is the account's only project role.
7. BigQuery, Explorer, the three dots beside `<project-id>`, Create
   dataset, four times, with Dataset ID `ks_landing`, `ks_marts`,
   `ks_analytics` and `ks_meta`. For each: Location type Multi-region,
   US. Leave table expiration off. Under Advanced options leave the
   storage billing model as Logical and time travel at 7 days. Create
   dataset.
8. For each of the four datasets: open it, Sharing, Permissions, Add
   principal: `bq-export@<project-id>.iam.gserviceaccount.com`, role
   BigQuery Data Editor. Save. The account cannot create or delete
   datasets.
9. IAM and admin, Quotas and system limits: filter on Service BigQuery
   API and on "Query usage per day per user". Select the row, Edit,
   enter 5 GiB in the unit the form shows (5,120 MiB, or 5 GiB), Submit
   request. Leave "Query usage per day" (the project quota) as it is.
10. Billing, Budgets and alerts: check that the existing $3 monthly
    budget covers project `<project-id>` and all services. Nothing to
    change.

### Neon

11. The role `ks_export` is created by one SQL statement block that the
    owner approves (see "The export role" below). Then, in the Neon
    console, project knot-shore, branch `knot-shore`, SQL Editor, as the
    database owner, set its password: `ALTER ROLE ks_export WITH
    PASSWORD '<a new random password of at least 16 characters>';`.
12. Build the connection string from the branch's direct (not pooled)
    host shown under Connect:
    `postgresql://ks_export:<password>@<direct host>/knot_shore?sslmode=require&channel_binding=require`.
    The export holds one transaction for the whole copy, so it uses the
    direct host.

### GitHub, repository `<owner>/knot-shore-platform`

13. Settings, Environments, New environment `bigquery`. Deployment
    branches and tags: Selected branches and tags, add rule `main`.
14. In the `bigquery` environment, Environment secrets, Add secret:
    `DATABASE_URL_EXPORT` = the connection string from step 12.
15. In the `bigquery` environment, Environment variables:
    - `BQ_PROJECT` = `<project-id>`
    - `GCP_EXPORT_WORKLOAD_IDENTITY_PROVIDER` =
      `projects/<project-number>/locations/global/workloadIdentityPools/<pool>/providers/github-platform`
    - `GCP_EXPORT_SERVICE_ACCOUNT` =
      `bq-export@<project-id>.iam.gserviceaccount.com`
16. Settings, Secrets and variables, Actions, Variables tab, New
    repository variable: `BQ_EXPORT_ENABLED` = `false`. It has to be a
    repository variable, because the job reads it before it enters the
    environment.

### First run

17. Set `BQ_EXPORT_ENABLED` to `true`.
18. Actions, daily-pipeline, Run workflow, branch `main`, target
    `production`, tick "Copy every table to BigQuery whole tonight". The
    load finds nothing to load if the day's run already happened; the
    export job then copies every table.
19. Check the job summary: 21 rows, each "ok", with equal rows read and
    rows in BigQuery. In BigQuery, open `ks_meta.export_runs` and
    `ks_analytics.sss_by_fiscal_period` and use Preview (free).
20. If anything is wrong, set `BQ_EXPORT_ENABLED` back to `false`; the
    daily load is not affected either way.

## The export role

`ks_export` logs in, reads what the API's read role `ks_reader` reads,
and cannot write: it is a member of `ks_reader`, so every table dbt
grants to `ks_reader` on each build is readable to it too, and its
transactions are read-only by default. Its 120-second statement limit
leaves room for a full copy, where `ks_reader`'s 5 seconds would not.
Role settings are not inherited through membership, so `ks_reader`'s own
settings are unchanged.

Run once on the live branch, as the database owner (the owner approves
this write):

```sql
CREATE ROLE ks_export LOGIN;
GRANT ks_reader TO ks_export;
ALTER ROLE ks_export SET default_transaction_read_only = on;
ALTER ROLE ks_export SET statement_timeout = '120s';
ALTER ROLE ks_export SET idle_in_transaction_session_timeout = '300s';
```

It is created in SQL, not through Neon's console or API, because roles
made there join `neon_superuser`. The password is set afterwards in the
SQL Editor (step 11), so it never passes through anything else.

To remove it: `DROP ROLE ks_export;` (it owns nothing).

## Running dbt by hand

```bash
python3.12 -m venv .venv-bq
.venv-bq/bin/pip install --require-hashes -r requirements-bigquery.txt
gcloud auth application-default login
export BQ_PROJECT=<project-id>
.venv-bq/bin/dbt build --target adhoc --project-dir bigquery --profiles-dir bigquery
.venv-bq/bin/dbt show --target adhoc --project-dir bigquery --profiles-dir bigquery \
  --inline "select * from {{ ref('sss_by_fiscal_year') }}"
```

The `adhoc` target caps each query at 1,000,000,000 bytes. Your own
account needs BigQuery Job User on the project and Data Editor on
`ks_analytics` (Data Viewer on the other datasets is enough to read).

The models' tests run without Google Cloud: `pip install --require-hashes
-r requirements-bigquery-ci.txt`, then `pytest tests/test_bigquery_models.py`
builds them on DuckDB from a small fixture.

## When the export fails

The job summary names each failed table and its error; `ks_meta.export_runs`
keeps the same rows (Preview is free).

| Error | What to do |
|---|---|
| `Not set in the bigquery environment: ...` | Add the named secret or variable (setup steps 14 and 15). |
| A failure in "Sign in to Google Cloud" | Check the provider's attribute condition (step 3), the service account binding (step 5) and the two variables in step 15. A run from a branch other than `main` is refused by design. |
| `... is new in the database (add it to bq_tables.py)` or `... is missing from the database` | The ETL changed a table. Update the table's columns in `scripts/bq_tables.py` in a pull request; the next night replaces that table whole if its schema changed (dispatch with the full-copy box ticked to do it at once). |
| `... is not in the database, or the export role cannot read it` | Check that `ks_reader` still has SELECT on the table and that `ks_export` is still a member of `ks_reader`. |
| `BigQuery has N rows, Postgres M` | The table changed in a way the monthly copy and the full copy that follows did not resolve. Dispatch with the full-copy box ticked. |
| `404 Not found: Dataset <project-id>:<dataset>` | Step 7 for that dataset: the Dataset ID exactly as written there, in the US multi-region. The other datasets' tables still load. |
| `Access Denied` on a dataset | Step 8 for that dataset. |
| `Quota exceeded` in the dbt step | The per-user or project query quota for the day is used up; the next day's build runs again. Look at who used it in BigQuery, Monitoring, or Jobs explorer. |
| `Query exceeded limit for bytes billed` in the dbt step | A model reads more than 200 MB. Check the model before raising the cap in `bigquery/profiles.yml`. |

A failed table keeps its old copy and its old watermark, so the next
successful night rewrites the same months. Two nights in a row of
failures open no issue; the third does.

To stop the export, set `BQ_EXPORT_ENABLED` to `false`. To remove it,
also delete the four datasets, the service account, the provider and the
`bigquery` environment, and drop the role.
