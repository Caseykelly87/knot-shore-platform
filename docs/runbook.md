# Runbook: the live pipeline

How to set up and operate the daily pipeline described in
[decision 0009](decisions/0009-daily-pipeline-design.md), on the hosting
in [decision 0008](decisions/0008-hosting-on-free-tiers.md). Settings are
named here, never given: values live only in the provider consoles and in
GitHub. Nothing in this repository deploys anything.

The job is `.github/workflows/daily-pipeline.yml`. Its steps are in
`scripts/daily_job.py`, which the compose stack's `daily` service also
runs, so `bash scripts/acceptance.sh` tests them before a change is
merged.

## Settings

| Name | Kind | Where | Used by |
|---|---|---|---|
| `LIVE_PIPELINE_ENABLED` | variable | GitHub, repository level | the job runs only when it is `true` |
| `DATABASE_URL_DIRECT` | secret | GitHub environment `production` | the job: migrations, loads, dbt (Neon direct URL, owner role) |
| `FRED_API_KEY`, `BLS_API_KEY` | secrets | GitHub environment `production` | the job's macro refresh |
| `REVALIDATE_SECRET` | secret | GitHub environment `production`, and the portal's Vercel project | the job's revalidation call; the portal's revalidate route |
| `API_BASE_URL`, `PORTAL_URL` | variables | GitHub environment `production` | the job's wake-up and checks |
| `DATABASE_URL` | secret | Google Secret Manager, read by Cloud Run | the API (Neon pooled URL, read-only role) |

`LIVE_PIPELINE_ENABLED` must be a repository variable: GitHub decides
whether to run a job before it loads the job's environment, so an
environment variable is not visible to the job's `if`.

## First-time setup

1. **Neon.** Create a project on Postgres 16. Keep the owner role's
   direct (non-pooled) connection string for the job. Create a second
   role for the API.
2. **Schema and seed.** From an ETL checkout on your machine, with the
   direct URL in `DATABASE_URL` for that shell only (never in a file in
   a repository), run `alembic upgrade head`, then
   `python -m src.grocery_cli load-canonical`. That loads the frozen
   window, 2024-01-01 to 2025-12-31. The job refuses an empty database.
3. **The API's read-only role.** As the owner, grant it `USAGE` on the
   schemas `grocery`, `ops`, `marts`, `raw` and `public_analytics`, and
   `SELECT` on their tables. dbt drops and recreates the mart tables on
   every build, so also run
   `ALTER DEFAULT PRIVILEGES FOR ROLE <owner role> IN SCHEMA marts GRANT SELECT ON TABLES TO <api role>`;
   without it the role cannot read the marts after the first build. The
   API treats that error like a database outage and serves its bundled
   files for a while, so the job's last check fails with source
   `fixture`.
4. **API.** Follow `docs/deploy.md` in the API repository. Its secret
   `DATABASE_URL` is the pooled URL of the read-only role.
5. **Portal.** In the Vercel project set `REVALIDATE_SECRET` (a long
   random value, for example from `openssl rand -hex 32`) and the API's
   address, then redeploy so the settings take effect.
6. **GitHub.** In this repository, create the environment `production`
   with the four secrets and two variables in the table above. Do not
   add required reviewers to it: a scheduled run would wait for an
   approval nobody gives. Then set the repository variable
   `LIVE_PIPELINE_ENABLED` to `true`.
7. **First run.** Actions, daily-pipeline, Run workflow, with no dates.
   The first run loads every date from 2026-01-01 through yesterday,
   one transaction per date. Check the job summary.

To stop the job, set `LIVE_PIPELINE_ENABLED` to anything but `true`.

## Re-run a day

Actions, daily-pipeline, Run workflow, with `start` and `end` both set
to the date. The job generates that date with the sim in a fresh folder
and re-loads it with `backfill`, which deletes the date's rows and
inserts the new ones in one transaction. Because the sim is
deterministic ([0010](decisions/0010-sim-on-bundled-economic-fixture.md)),
a re-run writes the same values unless the sim or ETL pin changed.

Limits: `end` must not be after yesterday in America/Chicago, and the
range may not start before the first loaded date or after the day after
the last one. Later dates are not re-detected.

## Backfill a range

- **Missing dates up to yesterday:** run the workflow with no dates. It
  loads every date after the last loaded one; this is also what each
  scheduled run does, so a missed day is caught up by the next run.
- **A range already loaded:** run the workflow with `start` and `end`.
  It re-loads the range in one transaction, as above.

## When a run fails

The job fails loudly: the failing step has a red mark and an error line,
the job summary shows what was reached, and the last step marks every
run row the job started as `failed` (or adds one, if it failed before
loading), so `/freshness` on the API shows `last_run.status: failed`.
Dates that `run-daily` committed before a failure stay loaded.

To read the run log, with the direct URL in `DATABASE_URL`:

```sql
SELECT run_id, started_at, status, macro_status,
       business_date_from, business_date_to, detail
FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 10;
```

| Failing step | What it means | What to do |
|---|---|---|
| Check the settings | a secret or variable is missing | add it by the name in the error |
| Migrate the database | Neon unreachable, wrong URL, or a migration failed | check Neon's status and `DATABASE_URL_DIRECT`; a migration error names the revision |
| Work out which dates | the database is empty, or a manual range is invalid | seed it (setup step 2), or fix the dates |
| Generate the dates with the sim | the sim failed or skipped a date | the error names the first missing date; run the same `generate` locally |
| Load the grocery data | validation, detection or the database failed | the run row's `detail` names the date and the error; fix, then run the workflow with no dates |
| Build the dbt marts | a model or a data test failed | the log names the test; the data is loaded and the API still answers, from the landing tables |
| Wake the API | Cloud Run did not answer `/health` | check the service in the Cloud Run console |
| Ask the portal to revalidate | the route refused or Vercel is down | a 401 or 403 means `REVALIDATE_SECRET` differs between GitHub and Vercel |
| Check that the API and the portal report the new data | a source, date or run id mismatch | the error says which; source `fixture` means the API cannot reach the database |

A macro refresh failure is a warning, not a failure: the run row says
`macro_status: failed`. Check `FRED_API_KEY` and `BLS_API_KEY` and the
two services' status pages; the next run tries again.

After fixing the cause, run the workflow with no dates. A new run row
that succeeds replaces the failed one as the last run.

## Rotate a secret

Change the value at its source, then everywhere it is stored, then run
the workflow once with no dates to prove it.

- `DATABASE_URL_DIRECT`: reset the owner role's password in Neon and
  update the GitHub secret.
- `DATABASE_URL` (API): reset the read-only role's password in Neon,
  add a new version of the secret in Secret Manager and deploy a new
  Cloud Run revision so it is read.
- `FRED_API_KEY`, `BLS_API_KEY`: issue a new key with the provider and
  update the GitHub secret.
- `REVALIDATE_SECRET`: generate a new value, set it in Vercel and
  redeploy the portal, then set it in GitHub. Until both match, the
  revalidation step fails.

## Re-enable a paused schedule

GitHub disables a public repository's scheduled workflows after 60 days
without repository activity. To turn it back on: Actions, daily-pipeline,
Enable workflow (or `gh workflow enable daily-pipeline.yml`). Then run
the workflow once with no dates; it loads every day missed while the
schedule was off.

## Restore from Neon history

Neon keeps the change history for a limited window (6 hours on the Free
plan). To undo a bad load or a mistaken manual change inside it:

1. Set `LIVE_PIPELINE_ENABLED` to `false` so no run starts meanwhile.
2. In the Neon console, open the branch, then Backup & Restore. Use
   Time Travel Assist to query the moment you want, then restore from
   history to that time. Neon keeps the state just before the restore as
   a branch named `<branch>_old_<timestamp>`; the connection string does
   not change.
3. Set `LIVE_PIPELINE_ENABLED` back to `true` and run the workflow with
   no dates. It loads every date after the restored database's last
   date, rebuilds the marts and revalidates the portal.

Outside the window, the grocery data can be rebuilt from code: on an
empty database, setup step 2 and one run with no dates reproduce every
value (only `load_id` differs), because the sim and the ETL are
deterministic. The run history in
`ops.pipeline_runs` and the macro series are not rebuilt that way; the
next macro refresh reloads the series from FRED and BLS.
