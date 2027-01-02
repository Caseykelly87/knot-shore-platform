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
| `API_BASE_URL`, `PORTAL_URL` | variables | GitHub environment `production` | the job's wake-up, revalidation and checks |
| `KS_READ_ROLE` | variable | GitHub environment `production` | the dbt step: the API's read-only role, granted the marts on every build |
| `KS_CHAIN` | variable | GitHub environment `production` (and `cutover` during a switch) | the chain the job generates and loads: `reference-8` or `knot-shore`, or the path, in the checkout, of a chain folder holding `chain.yaml` (and `detection_rules.yaml` for a chain with a trade-area profile of its own, which the job hands to the ETL); `knot-shore` when unset. The job stops before generating anything if the database holds another chain (see "Switching the live chain") |
| `DATABASE_URL` | secret | Google Secret Manager, read by Cloud Run | the API (Neon pooled URL, read-only role) |
| `DATABASE_URL_SECRET_VERSION` | variable | GitHub, the API repository | the version of `DATABASE_URL` the API's Deploy workflow deploys; `latest` when unset |
| `API_MODE`, `API_BASE_URL`, `REVALIDATE_SECRET` | settings | the portal's Vercel project | `online`, the API's address, and the same token as the GitHub secret; `API_PAGE_TIMEOUT_MS` is optional (default 15000; a page waits at most 20 seconds for the API in total) |
| `PUBLISH_FIXTURE_PAGES` | setting | the portal's Vercel project, Production, only during an API outage | the portal's build: `true` lets a production build publish pages built from fixtures (see "Deploying the portal during an API outage"); unset otherwise |
| `PORTAL_URL` | variable | GitHub, the portal repository | the portal's `deploy-check` workflow, which reads every page at that address after each production deployment; the workflow does nothing while it is unset |
| `CLERK_SECRET_KEY` | secret | GitHub environment `production` | the job's purge of expired triage demos: deletes their users at Clerk (see "Signed-in triage"); without it the purge removes the database rows only and warns |
| GitHub dispatch token | fine-grained personal access token | the `Authorization` header of the Cloud Scheduler job `daily-pipeline-dispatch` | the daily dispatch at 10:07 UTC (see "The daily trigger") |

`LIVE_PIPELINE_ENABLED` must be a repository variable: GitHub decides
whether to run a job before it loads the job's environment, so an
environment variable is not visible to the job's `if`.

A manual run may choose the environment `cutover` with the `target`
input. That environment holds only `DATABASE_URL_DIRECT` (a Neon
branch's direct URL), `KS_READ_ROLE` and `KS_CHAIN`; a cutover run
migrates, loads and builds that database and skips the macro refresh,
the wake-up, the revalidation and the checks, so nothing live is
touched. Scheduled and Cloud Scheduler runs always use `production`.

## First-time setup

1. **Neon.** Create a project on Postgres 16. Keep the owner role's
   direct (non-pooled) connection string for the job. Create a second
   role for the API with SQL (`CREATE ROLE ... LOGIN PASSWORD ...`), not
   in the Neon console, so that you control its grants. Build its pooled
   URL as `postgresql://<role>:<password>@<pooler host>/<db>?sslmode=require`.
   A URL the API cannot parse shows as `reason: not_configured` on its
   `/health`.
2. **Schema and seed.** From an ETL checkout on your machine, with the
   direct URL in `DATABASE_URL` for that shell only (never in a file in
   a repository), run `alembic upgrade head`, then
   `python -m src.grocery_cli load-canonical`. That loads the reference
   chain's frozen window, 2024-01-01 to 2025-12-31; set `KS_CHAIN` to
   `reference-8` in step 6. For the knot-shore chain, skip
   `load-canonical` and, after step 6, run the workflow once with `start`
   2024-01-01 and `end` yesterday: a run with dates loads them into an
   empty database, while a run without dates refuses one.
3. **The API's read-only role.** As the owner, grant it `USAGE` on the
   schemas `grocery`, `ops`, `raw` and `public_analytics` and `SELECT` on
   their tables, once: the migrations create them and nothing recreates
   them. Also alter the owner's default privileges in those schemas to
   grant `SELECT` on tables, so a table a later migration adds is
   readable too. `docker/read-role-grants.sql` holds these statements;
   the compose stack runs them for its own read-only role, and its api
   connects as that role, so the acceptance run fails if a grant is
   missing. The marts are different: dbt drops and recreates them on
   every build, so they are granted by the build itself when
   `KS_READ_ROLE` names the role (step 6), which also sets the role's
   default privileges in the `marts` schema, so no setup is needed for
   them here; the compose stack's grants file creates the schema early to
   show the same thing. The API's `docs/deploy.md`
   lists every role and setting the API needs, including the role's
   `statement_timeout`.
4. **API.** Follow `docs/deploy.md` in the API repository. Its secret
   `DATABASE_URL` is the pooled URL of the read-only role. The API
   repository's default branch must be `main`, or its Deploy workflow is
   never registered. Set the API repository's variable
   `DATABASE_URL_SECRET_VERSION` to the secret's version number: the
   Deploy workflow passes `DATABASE_URL:<that version>` to Cloud Run, and
   a revision reads exactly that version at every instance start. Left
   unset, the workflow passes `latest`, which Cloud Run reads each time
   an instance starts; the API scales to zero, so a new version of the
   secret would reach it at its next cold start.
5. **Portal.** In the Vercel project set `API_MODE` to `online`,
   `API_BASE_URL` to the API's address and `REVALIDATE_SECRET` to a long
   random value (for example from `openssl rand -hex 32`), then redeploy
   so the settings take effect. Until then the portal keeps serving its
   bundled fixtures. Set each one for the Production environment, and
   redeploy without the build cache. To check `REVALIDATE_SECRET`, send
   a POST to `/api/revalidate` with no token: it answers 401 when the
   secret is set and 503 when it is not.
6. **GitHub.** In this repository, create the environment `production`
   with the four secrets and four variables in the table above. Do not
   add required reviewers to it: a scheduled run would wait for an
   approval nobody gives. Then set the repository variable
   `LIVE_PIPELINE_ENABLED` to `true`.
7. **First run.** Actions, daily-pipeline, Run workflow, with no dates.
   The first run loads every date from 2026-01-01 through yesterday,
   one transaction per date. Check the job summary.
8. **The daily trigger.** Create the dispatch token and the Cloud
   Scheduler job as in "The daily trigger" below.

Store every secret without a trailing newline: a newline pasted with
the value becomes part of it and the comparison or the URL fails.

To stop the job, set `LIVE_PIPELINE_ENABLED` to anything but `true`.

## The daily trigger

Three things start the workflow, and each run says which in its job
summary (the Trigger row) and in `ops.pipeline_runs.trigger`:

| Trigger | What starts it | When |
|---|---|---|
| `cloud-scheduler` | the Cloud Scheduler job `daily-pipeline-dispatch` (region `us-central1`), which sends GitHub's `workflow_dispatch` request with the input `trigger=cloud-scheduler` | 10:07 UTC every day, retried up to 5 times within an hour if GitHub does not answer 2xx |
| `github-schedule` | the workflow's own cron, the backup | 11:23 UTC, best effort; usually after the dispatched run, so it finds nothing to load |
| `manual` | Actions, daily-pipeline, Run workflow (the `trigger` input defaults to `manual`) | when you run it |

A scheduled run (`cloud-scheduler` or `github-schedule`) that finds
nothing to load skips the dbt build and the warm-up when the API's
`/health` says `on_target: true`, the run before it in `recent_runs`
succeeded and every mart is `current`: an earlier run built the marts
and warmed the pages, and nothing has changed since. If the run before
it failed (say the 10:07 run loaded the day and then failed in dbt or
the warm-up) or a mart is behind the newest load, the run builds and
warms in full, which repairs it. It still loads (an up-to-date
run row and the macro refresh), still checks every page, and its summary
says why it skipped (`daily_job.py quiet-check`). A manual run always
does everything. A run with no date to load still runs the sim's
`init` (`daily_job.py generate` without dates), which writes the chain's
stores, and the load refreshes `grocery.dim_stores` from them, so a
change to the chain's places reaches the landing tables on the next run
whether or not it loads a date.

The compose stack's rehearsal records `compose-rehearsal`, and a run
started without a trigger (`load-canonical`, or a command run by hand
without `--trigger` or `KS_RUN_TRIGGER`) records none. A trigger name is
1 to 32 lower-case letters, digits, hyphens or underscores: the ETL's
check on `ops.pipeline_runs.trigger`, which the daily job applies too.

Why a scheduler outside GitHub, and what was weighed against it, is in
[decision 0016](decisions/0016-cloud-scheduler-dispatches-the-daily-run.md).

### The dispatch token

A fine-grained personal access token limited to this repository's
workflow runs. Its exact settings, its expiry date and the date to
rotate it by are kept in the owner's private notes, not in this
repository. It is stored in one place, the scheduler job's
`Authorization` header, which anyone who can view the job's
configuration in the Google Cloud project can read.

### Set up or change the job

With the Google Cloud CLI installed and signed in as the project's
owner (`gcloud auth login`, then `gcloud config set project <project>`),
from Git Bash in this repository:

```bash
bash scripts/setup_cloud_scheduler.sh            # or --project <project>, --location <region>
```

Without `--project` it uses gcloud's default project; if gcloud has
none, or cannot read its configuration, the script prints gcloud's
error and stops, and `--project knot-shore` (or `gcloud config set
project knot-shore`) is the fix. Under Git Bash it gives curl and gcloud
their file paths in Windows form (`cygpath -m`), which both read, and it
leaves Git Bash's own path conversion on (it unsets `MSYS_NO_PATHCONV` if
your shell sets it), because gcloud's launcher there needs it. If a check fails with "could not reach
api.github.com", the message carries curl's exit code and error line
(for example 6, the name did not resolve, or 7, no connection: check
the network or a proxy).

Run it only once the release that adds the workflow's `trigger` input
is on `main`: GitHub refuses a dispatch with an input the workflow does
not declare (422), every day. The script reads the workflow on `main`
first and stops if the input is missing.

It then asks for the token with a hidden prompt, checks that the token
can see the daily-pipeline workflow (it stops on a 401, 403 or 404
before changing anything), enables the Cloud Scheduler API if it is
off, creates the job or updates it in place, and prints the job's
state, its schedule and its next run. Add `--run-now` to send one
dispatch straight away: that starts a real run, which loads any missing
dates and otherwise only refreshes the pages. The script then waits up
to 90 seconds for Cloud Scheduler to make the attempt (it is not
immediate) and reads its result: accepted (exit 0), failed with a code
(exit 1, see "Check that GitHub received a dispatch"), or no attempt
yet within the 90 seconds (exit 3: the job is set up and the result is
simply not known yet; check it a minute later the same way).

On the way to the job the token is never printed, never on a command
line and never in a log. gcloud reads it from a settings file and curl
from a header file, both in a private temporary folder (only your user
can read it) that is removed however the script ends. gcloud normally
writes every argument of every command, including the headers it reads
from a settings file, to its log folder in plain text, so the script
turns gcloud's file logging off (`CLOUDSDK_CORE_DISABLE_FILE_LOGGING=1`),
and debug and HTTP output with it, for each gcloud call it makes.

**If you ran an earlier version of the script**, one without that
setting, the token is in gcloud's log folder: `%APPDATA%\gcloud\logs`
on Windows (in Git Bash, `"$APPDATA/gcloud/logs"`), `~/.config/gcloud/logs`
on Linux and macOS. Search it:

```bash
grep -rl github_pat_ "$APPDATA/gcloud/logs" 2>/dev/null   # Windows, Git Bash
grep -rl github_pat_ ~/.config/gcloud/logs 2>/dev/null    # Linux, macOS
```

If any file is listed, delete those log files and rotate the token
("Rotate the token" below): treat it as exposed, since any program or
backup that read that folder may have it.

Never run `gcloud scheduler jobs describe` without a `--format` that
names fields: the full output includes the `Authorization` header.

### Check that GitHub received a dispatch

1. The scheduler's side, the last attempt and its result:

   ```bash
   gcloud scheduler jobs describe daily-pipeline-dispatch --location us-central1 \
     --format="value(lastAttemptTime,status.code)"
   ```

   No code (or 0) after the time means GitHub answered 2xx (a dispatch
   answers 204). Any other code is a failed attempt; the HTTP status is
   in the job's log:

   ```bash
   gcloud logging read 'resource.type="cloud_scheduler_job" AND resource.labels.job_id="daily-pipeline-dispatch"' \
     --limit 5 --format="value(timestamp,httpRequest.status,jsonPayload.status)"
   ```

   401 means the token expired or was revoked (rotate it); 403 or 404
   that it lacks Actions write on this repository; 422 that the workflow
   is disabled or has no `trigger` input on `main`.
2. GitHub's side: Actions, daily-pipeline, filtered to the event
   `workflow_dispatch` (or `gh run list --workflow daily-pipeline.yml
   --event workflow_dispatch --limit 5`). A run should start within a
   minute or two of the attempt time, and its summary's Trigger row
   reads `cloud-scheduler (event workflow_dispatch; run row says
   cloud-scheduler)`. A run that is skipped, not failed, means
   `LIVE_PIPELINE_ENABLED` is not `true`.
3. The database's side, with the direct URL:

   ```sql
   SELECT run_id, started_at, "trigger", status, business_date_to
   FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 10;
   ```

   A morning with a `cloud-scheduler` row followed by `github-schedule`
   rows that loaded nothing is the normal pattern. A morning with only
   `github-schedule` rows means the dispatch did not arrive: start with
   step 1. Rows written before the ETL recorded triggers, and runs
   started without one (`load-canonical`), have no trigger.

The same history is public on the API, without a database login:
`<API_BASE_URL>/health` has `grocery_pipeline.recent_runs`, the last seven
runs newest first, each with its `run_id`, `status`, `macro_status`,
`trigger`, start and finish times, duration and row counts, and
`grocery_pipeline.on_target`, which is `true` once `data_through` has
reached `target_data_through` (yesterday in America/Chicago after 09:00
there, the day before until then). For example:

```bash
curl -s "$API_BASE_URL/health" | python -c "import json, sys; g = json.load(sys.stdin)['grocery_pipeline']; print('on_target', g['on_target'], 'target', g['target_data_through']); [print(r['run_id'], r['status'], r['trigger'], r['started_at']) for r in g['recent_runs']]"
```

`on_target: false` after 09:00 Chicago time means no run has loaded
yesterday yet: look at the newest rows' triggers to see which paths ran,
then follow "No run appears" below.

### Rotate the token

Before the expiry date: create a new token with the settings in the
owner's private notes, run `bash scripts/setup_cloud_scheduler.sh`
again and paste the new one (it replaces the header in place; add
`--run-now` to prove it), then delete the old token in GitHub. If the token has already expired, the 10:07
dispatch fails with 401 and the cron backup still loads the day; rotate
the same way.

The rotation date is in the owner's private notes. GitHub emails the
owner a week before a token expires; the dispatch alert ("Alerts")
reports the 401 if it expires anyway.

### Pause or remove the dispatch

```bash
gcloud scheduler jobs pause daily-pipeline-dispatch --location us-central1
gcloud scheduler jobs resume daily-pipeline-dispatch --location us-central1
```

Pausing leaves the GitHub crons running. To stop every trigger, set
`LIVE_PIPELINE_ENABLED` to anything but `true`: a dispatched run is then
skipped, not failed. To remove the dispatch for good, delete the job
(`gcloud scheduler jobs delete daily-pipeline-dispatch --location
us-central1`) and delete the token in GitHub.

## Release order for the chain-aware release

This release moves every service to the chain as data. The ETL's
revision 0005 renames `grocery.dim_stores.address` and its first dbt
build drops `marts.exception_list.source_load_id`, both of which the
API before this release reads.

The API and portal releases also change their offline copies: the API's
bundled fixtures and the portal's snapshots hold the knot-shore chain,
while the live database holds reference-8 until the switch. In between,
a page the portal renders while the API or its database is unreachable
shows knot-shore (24 stores in the snapshots) beside cached reference-8
pages (8 stores); the page's freshness line says it came from the
fixtures. To keep that window to hours, do the releases and the switch
on one day, in this order, starting after the day's last scheduled run
(11:23 UTC) has finished:

1. Deploy the API release (its repository's `main`, Deploy workflow),
   including its Deploy workflow change that reads the variable
   `DATABASE_URL_SECRET_VERSION`. It serves today's database unchanged:
   until the new ETL's first build it answers the dashboard and store
   summaries from the landing tables and `/health` says
   `served_from: landing`.
2. Deploy the portal release (Vercel). It reads the API's new store
   fields and falls back to the old ones.
3. Set `KS_CHAIN` to `reference-8` in the GitHub environment
   `production` (`gh variable set KS_CHAIN --env production --body
   reference-8 --repo Caseykelly87/knot-shore-platform`), then merge
   this platform release and run the job once with no dates
   (`gh workflow run daily-pipeline.yml --repo Caseykelly87/knot-shore-platform`).
   The run migrates to 0005 and passes the chain check (its summary's
   Chain row ends `(chain check success)`). A run that loads a date
   records the chain on its run row, and from then on the summary says
   `database holds reference-8` and `/health` shows `chain_id:
   reference-8`; on a day the scheduled runs already loaded, this run
   has nothing to load and both still show no chain, which the job reads
   as reference-8. The migration runs before the chain check, so if
   `KS_CHAIN` was left unset the run stops after migrating, and the API
   shows no street for the stores until the next run gets past the
   chain check: set it and run again. Every run that gets that far
   refreshes the store dimension, whether or not it loads a date.
4. Switch the live chain, steps 1 to 6 below. The longest step is the
   backfill (step 3); see the rehearsal times there.

The new API must be deployed before any ETL build on the new schema:
the ETL release ships only through this repository's pins, so step 1
before step 3 is the whole rule. If the switch cannot be finished the
same day, the mixed offline state above lasts until it is; nothing else
is affected, and the switch can be resumed at the step where it
stopped.

## Switching the live chain

The live database holds one chain's history. Moving to another (from
`reference-8` to `knot-shore`) means building the new chain's whole
history in a separate database, checking it through a second API
revision that takes no traffic, and then pointing the job and the API
at it. The old database stays untouched until the new one has run on
its own for a week, so the switch can be undone by pointing the
settings back ([0017](decisions/0017-switch-the-live-chain-through-a-rebuilt-branch.md)).

The API moves at one command. Before the switch it is pinned to the
version number of `DATABASE_URL` it reads (step 4, through the API
repository's variable `DATABASE_URL_SECRET_VERSION`), so adding the new
database's version changes nothing live. The switch is the command that
sends traffic to a revision deployed with the new version's number
(step 6.5); the rollback sends it to a revision deployed with the old
number. The variable always names the version the next Deploy run
should read, so a later deploy keeps the API where the switch left it.

Who does what: steps marked **owner** handle a connection string or a
password and are done by the owner in the Neon, GitHub or Google Cloud
console. Steps marked **operator** pass only names, flags and
non-secret values and are run from the command line, signed in to `gh`
and `gcloud` as the owner. No connection string passes through that
shell: the backfill runs as a dispatch of this repository's workflow,
which reads the branch's URL from a GitHub environment secret, rather
than as a local command, which would need the URL in the shell running
it.

Times below are from a rehearsal on a local Postgres with the pinned
services: generating knot-shore from 2024-01-01 to 2026-12-08 in one sim
process took 112 seconds on two cores, loading those 1,073 dates (24,580 store rows,
245,566 department rows, 2,015 flags) 9 seconds, and the first dbt build
14 seconds; the database was 74 MB. On a GitHub runner against Neon
expect the load and the build to take longer, within the job's hour.

### 1. Create the branch (owner, Neon console)

1. Neon console, the project, Branches, New branch: parent the
   production branch, from its current head, name `knot-shore`. The
   branch gets a copy of the data and of the roles, with the same
   passwords, and its own compute endpoint, so its connection strings
   differ from production's only in the host.
2. Copy two connection strings for the branch from Connect: the owner
   role's direct (non-pooled) URL and the API's read-only role's pooled
   URL, with `sslmode=require`, as in First-time setup.
3. In the branch's SQL Editor (the branch selected, as the owner role),
   clear the copied grocery history, run log and marts. This runs on the
   branch only; check the branch name at the top of the editor first.

   ```sql
   BEGIN;
   DO $$
   DECLARE
     landing text;
   BEGIN
     SELECT string_agg(format('%I.%I', schemaname, tablename), ', ')
       INTO landing FROM pg_tables WHERE schemaname = 'grocery';
     EXECUTE 'TRUNCATE ' || landing || ', ops.pipeline_runs';
   END $$;
   DO $$
   DECLARE
     mart record;
   BEGIN
     FOR mart IN SELECT tablename FROM pg_tables WHERE schemaname = 'marts' LOOP
       EXECUTE format('DROP TABLE IF EXISTS marts.%I CASCADE', mart.tablename);
     END LOOP;
   END $$;
   COMMIT;
   SELECT (SELECT count(*) FROM grocery.store_daily_metrics) AS store_rows,
          (SELECT count(*) FROM ops.pipeline_runs) AS runs,
          (SELECT count(*) FROM pg_tables WHERE schemaname = 'marts') AS mart_tables;
   ```

   The last statement must print `0 | 0 | 0`. Why: the ETL refuses to
   load a chain other than the one the database's runs recorded, and
   the job refuses knot-shore on top of reference-8 history, so the
   branch must start empty. The schemas, the macro series, the grants on
   the landing tables and the default privileges on `marts` stay; dbt
   creates the marts again and grants them to `KS_READ_ROLE`.

### 2. Point a cutover environment at the branch

1. **operator:** create the environment and its variables.

   ```bash
   gh api -X PUT repos/Caseykelly87/knot-shore-platform/environments/cutover
   gh variable set KS_CHAIN --env cutover --body knot-shore --repo Caseykelly87/knot-shore-platform
   gh variable set KS_READ_ROLE --env cutover --body "<the read-only role's name>" --repo Caseykelly87/knot-shore-platform
   ```

2. **owner:** GitHub, the repository, Settings, Environments, `cutover`,
   add the secret `DATABASE_URL_DIRECT` with the branch's direct URL.
3. **operator:** check the names are there (the commands print names, not
   values): `KS_CHAIN` and `KS_READ_ROLE` as variables,
   `DATABASE_URL_DIRECT` as the secret. Without `KS_READ_ROLE` the
   build does not grant the marts to the API's role, and step 5.3 shows
   `served_from: landing`.

   ```bash
   gh variable list --env cutover --repo Caseykelly87/knot-shore-platform
   gh secret list --env cutover --repo Caseykelly87/knot-shore-platform
   ```

### 3. Build the knot-shore history in the branch (operator)

```bash
gh workflow run daily-pipeline.yml --repo Caseykelly87/knot-shore-platform \
  -f target=cutover -f start=2024-01-01 -f end=<yesterday in America/Chicago>
```

The run migrates the branch to the ETL's head, checks it holds no other
chain (it is empty), generates knot-shore from 2024-01-01 through the end
date, loads it in one transaction with `backfill`, and builds the marts.
Its summary must say Environment `cutover`, Chain `KS_CHAIN knot-shore;
database holds knot-shore`, and dbt `ERROR=0`. If a day has passed
before the switch, run it again with no dates (`-f target=cutover`
only): it loads every date after the branch's last one.

Every run of the workflow, production or cutover, is in one concurrency
group. GitHub keeps one pending run per group and cancels the older
pending one when another queues, so a cutover run waiting behind a
running one is cancelled if a scheduled run queues after it. Dispatch a
cutover run only when this shows no run in progress or queued, and not
within an hour before 10:07 or 11:23 UTC; if it still ends as
cancelled, dispatch it again.

```bash
gh run list --workflow daily-pipeline.yml --repo Caseykelly87/knot-shore-platform --limit 3
```

### 4. Pin the live API to the secret version it reads (operator)

The API's Deploy workflow gives the service
`DATABASE_URL=DATABASE_URL:<version>`, where the version is the API
repository's variable `DATABASE_URL_SECRET_VERSION`, or `latest` while
it is unset. Cloud Run reads the secret when each instance starts, and
the API scales to zero, so with `latest` adding a version of the secret
moves the live API at its next cold start. This step pins the version
the API reads today. From here on, a new version of `DATABASE_URL`
changes nothing live; only step 6.5, which sends traffic to a revision
deployed with the new version's number, moves the API. Do steps 4 to 6
on the same day.

1. Find the version the API reads now and write it down as N; rollback
   uses it. It is the `key` of the `DATABASE_URL` entry the first
   command prints, or, when that key is `latest`, the number the second
   command prints.

   ```bash
   gcloud run services describe economic-data-api --project knot-shore --region us-central1 \
     --format 'yaml(spec.template.spec.containers[0].env)'
   gcloud secrets versions describe latest --secret DATABASE_URL --project knot-shore \
     --format 'value(name.basename())'
   ```

2. Set the variable to N, run the Deploy workflow and wait for it. The
   third command prints the id of the run the second one started (the
   newest `workflow_dispatch` run) for the fourth.

   ```bash
   gh variable set DATABASE_URL_SECRET_VERSION --repo Caseykelly87/economic-data-api --body <N>
   gh workflow run deploy.yml --repo Caseykelly87/economic-data-api --ref main
   gh run list --workflow deploy.yml --repo Caseykelly87/economic-data-api --limit 1 \
     --json databaseId,event,createdAt
   gh run watch <run id> --repo Caseykelly87/economic-data-api --exit-status
   ```

3. Check the serving revision.

   ```bash
   gcloud run services describe economic-data-api --project knot-shore --region us-central1 \
     --format 'yaml(spec.template.spec.containers[0].env,status.traffic)'
   ```

   The `DATABASE_URL` entry must show `key: '<N>'`, and the traffic one
   entry with `latestRevision: true` and `percent: 100`. If the key is
   `latest`, the API's Deploy workflow does not read the variable yet
   (release step 1 deploys the version that does): stop here. Version N
   is the value the API already reads, so `<API_BASE_URL>/health` still
   says `chain_id: reference-8`.

### 5. Check the branch through a second API revision (operator, after one owner step)

From here until step 6.5, merge nothing to the API's `main`: the
revision below takes no traffic, which holds all traffic on the step 4
revision by name, so a Deploy run in between would add a revision that
serves nothing and that 6.5 would send traffic to.

1. **owner:** Google Cloud console, Secret Manager, create the secret
   `DATABASE_URL_CUTOVER` with the branch's pooled read-only URL.
2. **operator:** let the API's runtime account read it, and deploy a
   revision that reads it and takes no traffic.

   ```bash
   gcloud secrets add-iam-policy-binding DATABASE_URL_CUTOVER --project knot-shore \
     --member "serviceAccount:<runtime account>" --role roles/secretmanager.secretAccessor
   gcloud run services update economic-data-api --project knot-shore --region us-central1 \
     --update-secrets DATABASE_URL=DATABASE_URL_CUTOVER:latest --no-traffic --tag cutover
   gcloud run services describe economic-data-api --project knot-shore --region us-central1 \
     --format 'value(status.traffic)'
   ```

   The last command lists the tag's URL, `https://cutover---<service host>`.
3. **operator:** check it. `/health` must say `mode: database`,
   `served_from: mart`, `chain_id: knot-shore` and the end date as
   `data_through`; `/summary/stores` must list the stores open by then
   (26 from 2026-10-19 to 2027-03-14) and `/summary/stores/<an unopened
   id>` answer 404.

   ```bash
   curl -fsS https://cutover---<service host>/health | python3 -m json.tool | head -40
   curl -fsS https://cutover---<service host>/summary/stores | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["stores"]))'
   ```

### 6. Switch production to the branch

Start after the day's runs have finished (the dispatch at 10:07 UTC and
the cron at 11:23 UTC). Nothing live changes until 6.5; 6.5 and 6.6 go
back to back.

1. **operator:** if the branch is behind yesterday, run step 3's command
   with `-f target=cutover` only, and wait for it. This must come
   before the pause: the workflow skips every run, a cutover run too,
   while `LIVE_PIPELINE_ENABLED` is not `true`.
2. **operator:** pause the job, wait until no run is in flight, then set
   its chain. The pause stops only runs that have not started: GitHub
   has started a scheduled run hours after its cron time, and such a
   run could still write the old branch after 6.3 records its last run.

   ```bash
   gh variable set LIVE_PIPELINE_ENABLED --body false --repo Caseykelly87/knot-shore-platform
   gh run list --workflow daily-pipeline.yml --repo Caseykelly87/knot-shore-platform --status in_progress
   gh run list --workflow daily-pipeline.yml --repo Caseykelly87/knot-shore-platform --status queued
   gh variable set KS_CHAIN --env production --body knot-shore --repo Caseykelly87/knot-shore-platform
   ```

   Run the third line only once both lists are empty; repeat them every
   minute until they are (`gh run watch <id>` follows one run). A run
   that starts after the pause is skipped.
3. **owner:**
   - GitHub environment `production`: set `DATABASE_URL_DIRECT` to the
     branch's direct URL.
   - Secret Manager, `DATABASE_URL`: add a new version with the
     branch's pooled read-only URL. The API is pinned to N, so this
     changes nothing live.
   - Neon SQL Editor, the old (production) branch selected: run
     `SELECT max(run_id) AS last_run FROM ops.pipeline_runs;` and write
     the number down. Rollback checks that nothing wrote the old branch
     after the switch.
4. **operator:** find the new version's number (call it M; it must be
   greater than N), deploy a revision that reads it with no traffic,
   check it as in step 5.3, and only then set the API's variable to M so
   every later deploy reads it.

   ```bash
   gcloud secrets versions describe latest --secret DATABASE_URL --project knot-shore \
     --format 'value(name.basename())'
   gcloud run services update economic-data-api --project knot-shore --region us-central1 \
     --update-secrets DATABASE_URL=DATABASE_URL:<M> --no-traffic --tag switch
   curl -fsS https://switch---<service host>/health | python3 -m json.tool | head -40
   gh variable set DATABASE_URL_SECRET_VERSION --repo Caseykelly87/economic-data-api --body <M>
   ```

   `/health` must say `chain_id: knot-shore` with yesterday as
   `data_through` before the variable is set. If it does not, version M
   holds another URL than `DATABASE_URL_CUTOVER`: the owner adds a
   corrected version and this step is repeated with its number. If the
   switch stops here, the variable still names N, so a later Deploy run
   keeps the API on the old branch. Nothing live has changed yet.
5. **operator:** the switch. This command moves the live API to the
   branch, and it is the only one that does:

   ```bash
   gcloud run services update-traffic economic-data-api --project knot-shore --region us-central1 \
     --to-latest --remove-tags cutover,switch
   ```

   Check `<API_BASE_URL>/health`: `chain_id: knot-shore`. Traffic now
   follows the latest revision again, and a Deploy run reads M, so
   merges to the API's `main` are safe from here.
6. **operator:** at once, resume and run the job:
   `gh variable set LIVE_PIPELINE_ENABLED --body true --repo Caseykelly87/knot-shore-platform`,
   then `gh workflow run daily-pipeline.yml --repo Caseykelly87/knot-shore-platform`.
   Until its revalidation step finishes, the portal mixes the chains:
   pages cached before 6.5 show reference-8 and any page rendered after
   it shows knot-shore. The branch is up to date (6.1), so the run has
   at most a day to load and reaches the revalidation quickly. Its
   summary must say Environment `production`, Chain `KS_CHAIN
   knot-shore; database holds knot-shore`, and Portal revalidation with
   the page count from the API's lists (41 while 26 stores are open).
   The portal's `/stores` then lists the knot-shore stores.

From the switch until clean-up, nothing may write the old branch: its
URL is in no setting, and the ETL must not be run by hand against it
(the manual commands under First-time setup and Restore from Neon
history).

### Roll back

Before the old branch is deleted, the switch is undone the same way it
was made: the API's variable back to N, and traffic to a revision pinned
to N. The job then fills the reference-8 dates missed in between. Merge
nothing to the API's `main` from step 3 to step 4.

1. **operator:** pause the job, wait until no run is in flight (the two
   `gh run list` commands of 6.2 both print nothing), then set the chain
   back:
   `gh variable set LIVE_PIPELINE_ENABLED --body false --repo Caseykelly87/knot-shore-platform`,
   then `gh variable set KS_CHAIN --env production --body reference-8 --repo Caseykelly87/knot-shore-platform`.
2. **owner:**
   - GitHub environment `production`: `DATABASE_URL_DIRECT` back to the
     old branch's direct URL.
   - Neon SQL Editor, the old branch selected: `SELECT max(run_id) AS
     last_run FROM ops.pipeline_runs;` must print the number written
     down in 6.3. If it is higher, something wrote the old branch after
     the switch: look at `SELECT run_id, started_at, status, detail FROM
     ops.pipeline_runs WHERE run_id > <that number> ORDER BY run_id;`
     before going on.
3. **operator:** deploy a revision pinned to N with no traffic, check it,
   then set the API's variable back to N:

   ```bash
   gcloud run services update economic-data-api --project knot-shore --region us-central1 \
     --update-secrets DATABASE_URL=DATABASE_URL:<N> --no-traffic --tag rollback
   curl -fsS https://rollback---<service host>/health | python3 -m json.tool | head -40
   gh variable set DATABASE_URL_SECRET_VERSION --repo Caseykelly87/economic-data-api --body <N>
   ```

   `/health` must say `chain_id: reference-8` (or `null` if the old
   branch's runs predate the chain column) before the variable is set.
4. **operator:** the rollback, then at once resume and run the job with no
   dates (it loads the missed dates and revalidates the portal; the
   portal mixes the chains until it has):

   ```bash
   gcloud run services update-traffic economic-data-api --project knot-shore --region us-central1 \
     --to-latest --remove-tags rollback
   gh variable set LIVE_PIPELINE_ENABLED --body true --repo Caseykelly87/knot-shore-platform
   gh workflow run daily-pipeline.yml --repo Caseykelly87/knot-shore-platform
   ```

### Clean up

- Delete the test tags if step 6.5 did not (`gcloud run services
  update-traffic economic-data-api --project knot-shore --region
  us-central1 --remove-tags cutover,switch`; after a rollback, `rollback`
  too), the secret
  `DATABASE_URL_CUTOVER` (`gcloud secrets delete DATABASE_URL_CUTOVER
  --project knot-shore`), and the GitHub environment `cutover`
  (`gh api -X DELETE repos/Caseykelly87/knot-shore-platform/environments/cutover`).
  The `cutover` revision still names that secret, but it takes no
  traffic and does not start again.
- Delete the old branch only after seven daily runs in a row on the new
  one succeeded with `chain_id: knot-shore` and `on_target: true` on
  `/health`: until then it is the rollback. Neon's history window on the
  Free plan is 6 hours, so it is no substitute. The old branch holds the
  only copy of the reference chain's live run history; its grocery data
  can be rebuilt from code (see "Restore from Neon history"). In the
  Neon console, set the new branch as the project's default branch, then
  delete the old one.

## Re-run a day

Actions, daily-pipeline, Run workflow, with `start` and `end` both set
to the date. The job generates that date with the sim in a fresh folder
and re-loads it with `backfill`, which deletes the date's rows and
inserts the new ones in one transaction. Because the sim is
deterministic ([0010](decisions/0010-sim-on-bundled-economic-fixture.md)),
a re-run writes the same values unless the sim or ETL pin changed.

Limits: `end` must not be after yesterday in America/Chicago, and the
range may not start before the first loaded date or after the day after
the last one. Later dates whose look-back windows read a re-loaded date
(each store's next 28 rows, and the dates 364 days on) are detected
again in the same transaction, and only those whose flags change are
rewritten.

## Backfill a range

- **Missing dates up to yesterday:** run the workflow with no dates. It
  loads every date after the last loaded one; this is also what each
  dispatched and scheduled run does, so a missed day is caught up by the
  next run.
- **A range already loaded:** run the workflow with `start` and `end`.
  It re-loads the range in one transaction, as above.

## Detect a range again

After a change to the detection rules, the flags already stored were
detected with the old rules. The `redetect` workflow detects a loaded
range again with the pinned ETL's rules for the chain the database
holds ([0021](decisions/0021-per-rule-detection-floors-and-a-time-based-holdout.md)),
and rewrites only the dates whose flags change. The daily run never does
this.

1. **Dry run.** Actions, redetect, Run workflow, on `main`, with `start`
   and `end` (for the whole history, the first and the last loaded date)
   and `dry_run` left ticked. The ETL makes every change in one
   transaction and rolls it back, run row included; only a run id
   number is used up. The job summary shows the flags per rule before
   and after, the dates whose flags would change and the triage rows
   that would be left without their flag (they are kept, and show as
   orphans once the marts are rebuilt).
2. **Approval.** The owner reads the counts and says go. A kept run
   changes public figures, so it waits for that.
3. **Kept run.** The same dispatch with `dry_run` unticked. It writes one
   run row (trigger `manual`) with the range and the changes in
   `detail`; the changed dates' rows take its `load_id`. It then
   dispatches daily-pipeline with trigger `manual`, which starts once the
   redetect has finished (the two share a concurrency group), loads any
   missing date, rebuilds the marts for the changed dates, refreshes and
   checks the portal's pages, and exports to BigQuery. More than six
   changed months make the export copy those tables whole (no query, so
   no bytes billed; the load jobs are free).

If the redetect step exits 3, a load started elsewhere holds the ETL's
run lock and nothing changed: run it again later. Any other failure of a
kept run is in its run row's `detail`, and the flags are as they were,
since the change is one transaction.

## Alerts

Three things tell the owner that the pipeline needs a look; none needs
anyone to watch the Actions tab.

- **A failed run** (any trigger, production or cutover): the workflow's
  `alert` job opens an issue titled "Daily pipeline failed", or adds a
  comment to the open one, with a link to the run. GitHub emails the
  repository's watchers about a new issue and a new comment; the owner
  watches the repository by default. Close the issue once fixed: the
  next failure opens a new one. GitHub's own email for a failed run
  also reaches the person who triggered it (for a dispatch, the token's
  owner) if their notification settings allow it, but the issue does
  not depend on that.
- **A failed dispatch**: Cloud Scheduler's attempt is not 2xx, so no
  run starts and the workflow cannot report it. 422 means GitHub
  disabled the workflow (60 days without a commit, see "Re-enable a
  paused schedule") or main lacks the trigger input; 401 or 403 means the
  token expired or was revoked. The owner sets up a Cloud Monitoring
  alert once, which emails at most once an hour:

  ```bash
  bash scripts/setup_scheduler_alert.sh --email <owner address> --project knot-shore
  ```

  `--email` creates the notification channel and needs gcloud's beta
  component (`gcloud components install beta`); `--channel
  projects/knot-shore/notificationChannels/<N>` uses one made in the
  console instead. The policy is named "Daily pipeline dispatch failed"
  and fires on any Cloud Scheduler log entry of severity ERROR for the
  job `daily-pipeline-dispatch` in `us-central1`. The script prints a
  `gcloud logging read` command; run it to see that the job's attempts
  are logged under that resource. Run the script again to change the
  channel; it updates the policy in place.
- **Dates to remember**: the dispatch token's rotation date (kept in
  the owner's private notes; "Rotate the token"), and the scheduled
  workflow is disabled 60 days after the last commit on `main` ("Re-enable
  a paused schedule" gives the command for the date).

## When a run fails

The job fails loudly: the failing step has a red mark and an error line,
the job summary shows what was reached, and the last step marks every
run row the job started as `failed` (or adds one, if it failed before
loading), so `/freshness` on the API shows `last_run.status: failed`.
Dates that `run-daily` committed before a failure stay loaded.

The BigQuery export job is not part of this: a red export job leaves
the run green and is covered in [docs/bigquery.md](bigquery.md), "When
the export fails".

To read the run log, with the direct URL in `DATABASE_URL`:

```sql
SELECT run_id, started_at, status, macro_status,
       business_date_from, business_date_to, detail
FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 10;
```

| Failing step | What it means | What to do |
|---|---|---|
| Check the settings | a secret or variable is missing | add it by the name in the error |
| Name what triggered the run | a manual dispatch with a `trigger` input other than `manual` or `cloud-scheduler` | run it again with the input empty or `manual` |
| Migrate the database | Neon unreachable, wrong URL, or a migration failed | check Neon's status and `DATABASE_URL_DIRECT`; a migration error names the revision |
| Check the database holds the chain | the database holds another chain than the environment's `KS_CHAIN` (the error names both), or it holds history from before runs recorded a chain, which is `reference-8`, and `KS_CHAIN` is not | nothing was generated or loaded. Set `KS_CHAIN` in the environment to the chain the database holds, or point `DATABASE_URL_DIRECT` at the database built for the chain (see "Switching the live chain"); never load a second chain into one database |
| Work out which dates | the database is empty, or a manual range is invalid | seed it (setup step 2), or fix the dates |
| Generate the dates with the sim | the sim failed or skipped a date, or `KS_CHAIN` names a path that is not a chain folder | the error names the first missing date or the setting; run the same `generate` locally |
| Load the grocery data | validation, detection or the database failed | the run row's `detail` names the date and the error; fix, then run the workflow with no dates |
| Build the dbt marts | a model or a data test failed; or "a grocery load held the grocery run lock for 600 s": the build runs under the ETL's run lock (so no load commits between two marts' watermark reads) and waited 10 minutes for another load that held it | the log names the test; for the lock, find the other load (a manual command or backfill) and run the workflow again once it ends; either way the data is loaded and the API still answers, from the landing tables (`served_from: landing`, see below). A warning "could not release the grocery run lock" after a good build is not a failure by itself: the lock's session was lost, and the lock went with it. The step then reads the newest landing load id again and fails with "load N committed during the build" when a load committed while the lock was gone; run the workflow again (or `run_dbt.py build`) so every mart reads the same loads |
| Wake the API | Cloud Run did not answer `/health` within the retries (a 503 with `Retry-After` is waited out) | check the service in the Cloud Run console |
| Revalidate the portal and warm its pages | the API's `/summary/stores` or `/summary/departments` lists nothing, so there is no warm list; 401: `REVALIDATE_SECRET` differs between GitHub and Vercel; 503: the portal has no `REVALIDATE_SECRET`; 409 `upstream_serving_fixtures` or 502 `upstream_unavailable`: the API is not serving its database, so the portal kept its cached pages; 409 `run_in_progress` after every retry: a run row is stuck at `running`; after a 200, a listed page that answers other than 200 after its tries, or has no element saying what it was built from; or "portal pages not built from the database ... after 2 recovery round(s)": a page kept rendering from the portal's fixtures through both recovery rounds; or "... after 3 re-clear(s)": a page kept showing the database with another date through three re-clears (see below) | the summary's Portal revalidation row names the pages and counts the recovery rounds, re-clears and retried requests; for fixture pages check the API's latency and logs, then run the workflow by hand with no dates |
| Check that the API and the portal show the new data | a source, date or run id mismatch on `/freshness`, or a listed page no longer showing the database and the new date | the error says which; source `fixture` means the API cannot reach the database |
| Check the macro refresh | the macro refresh failed in each of the last 3 runs that tried it, or in each of the last 3 that the same scheduled trigger started | see "The macro refresh" below; nothing else needs fixing |

### No run appears

The Cloud Scheduler job dispatches the workflow at 10:07 UTC (04:07 in
Chicago in winter), and the workflow's own cron fires at 11:23 UTC as
the backup, because GitHub starts scheduled workflows on a best-effort
basis and can start one late or drop it. A run after a successful one
finds no dates to load, skips the build and the warm-up, checks the
pages and ends in about a minute. If no run appears at the expected
time:

1. Check that GitHub received the 10:07 dispatch ("The daily trigger"
   above), then the Actions tab for the cron firing, allowing a delay of
   an hour or so.
2. If it is still missing, run the workflow by hand with no dates
   (Actions, daily-pipeline, Run workflow). The data is filled from the
   last loaded date through yesterday, so nothing is lost by waiting.
3. If no scheduled run has appeared for days, see "Re-enable a paused
   schedule" below.

### A page built from the fixtures during revalidation

When the API is slow while the job warms a page, the portal builds that
page from its bundled fixtures and keeps it for 300 seconds; reading it
again within that time returns the same page. The first request after
the 300 seconds returns it once more and renders it again in the
background, and the next request gets the new render. So the job
finishes the pass, waits 315 seconds (`FALLBACK_RETRY_SECONDS` plus
`RECOVERY_MARGIN_SECONDS` in `scripts/daily_job.py`), then reads only
the pages that fell back, four times 10 seconds apart, until each shows
the database and the new date: a recovery round. A page that falls back
again gets a second round; after two the step fails. The other pages
are not touched, so one slow render costs one page's render, not the
whole list's. Each round is a line in the step's log naming the pages,
and the summary's Portal revalidation row gives the counts, so a run
that needed a round is green but visible.

A page that shows the database with another date is different: the
portal keeps it until the next clear, so waiting cannot help. The job
clears the portal again (a re-clear) after a wait (30 s, then 60 s, then
120 s, 210 s in all, `RECLEAR_WAIT_BUDGET_SECONDS`) and warms every page
again, at most three times.

The step's limit is 30 minutes. A page can take up to 30 seconds: the
portal waits at most 20 seconds for the API (15 seconds a request) and
its data pages stop at their 30-second `maxDuration`; the job reads each
page for up to 60 seconds (`HTTP_TIMEOUT_SECONDS`), so it never gives up
on a page the portal is still rendering. For today's 41 pages at 30
seconds each that is the two list reads (120 s), one pass (the first page
alone, then 40 in 10 rounds of four: 330 s) and two recovery rounds (315 s
of waiting and 30 s between reads each: 690 s), 1,140 s in all; 49 pages
take 1,200 s. The 30 minutes cover up to 129 pages at that rate. Today's
41 pages take a pass of about a minute when the API is awake.

A run that finds another load holding the ETL's run lock (a manual
command on a laptop, for example) is not a failure: the load step warns
"another grocery load is running", nothing is loaded, the later steps
are skipped and the job ends green. The next run picks up the dates.

### The macro refresh

After the grocery load, the load step refreshes the macro series from
three sources: FRED (`FRED_API_KEY`), BLS (`BLS_API_KEY`) and the USDA
ERS Food Price Outlook (no key; a CSV the ETL finds on the ERS page).
A source that fails does not stop the others, and the grocery load is
not affected. The run row says `macro_status: failed`, the "Read the
run's outcome" step adds a warning, and the API's `/health` shows the
refresh under `macro_pipeline.last_refresh`. The load step's log has one
error line per failing source, `<source> failed for <label>: <error>`:
`FRED failed for <series>`, `BLS failed for batch` or `ERS failed for
price outlook`.

- FRED or BLS: an HTTP error or a refused key. Check the key and the
  service's status page.
- ERS: the page or the CSV moved (`ERS CSV URL returned 404`), the CSV
  changed layout (the error lists the columns it found), or it parsed
  but matched none of the categories the ETL maps (`ERS price outlook
  parsed to zero rows`). ERS renames its files when it publishes; the
  fix is in the ETL's `src/extract.py` or its category map, then a new
  ETL pin here.

One or two failed refreshes in a row stay a warning, since the next run
tries again. When the last 3 runs that tried the refresh all failed
(runs that skipped it do not count), the "Check the macro refresh"
step, which runs after the portal's pages are refreshed, fails the job
with the run ids. The grocery data stays loaded, the pages stay
refreshed, and the run rows are not marked failed. The count is
`MACRO_FAILURES_TO_FAIL` in `scripts/daily_job.py`. After the fix, the
next run whose refresh succeeds ends the streak.

A scheduled run keeps a second count, over the runs its own trigger
started (`cloud-scheduler` at 10:07 UTC, `github-schedule` for the
backup), and fails the same way when the last 3 of those that tried the
refresh all failed. Without it, a refresh that fails every morning is
never reported while the backup run succeeds each afternoon: the
success in between resets the count over every run, as it did on
Dec 19 and 20, 2026. The error then names the trigger ("the last 3
cloud-scheduler runs"), and the job summary's "Macro refresh" row
shows both counts. The series are still refreshed by the other run, so
look for what differs at that time of day: a source that times out in
the morning, for example. A success by the same trigger ends its
streak. A run by hand is counted only among every run.

After fixing the cause, run the workflow with no dates. A new run row
that succeeds replaces the failed one as the last run.

## When the API answers from the landing tables

`GET /health` on the API reports `grocery_pipeline.served_from`:

- `mart`: every serving mart is readable and current, so each `/summary/*`
  answer comes from one select on a dbt mart.
- `landing`: at least one mart is not, so summaries are computed from the
  landing tables at request time. The figures are the same (the platform
  compares them on every acceptance run) but the queries are heavier and
  each answer is reused for at most 60 seconds per API instance
  (`LANDING_TTL_SECONDS` in the API), so a busy database is more likely
  to answer 503 with `Retry-After`.
- `fixture`: the API is not serving its database at all; see "When the
  portal shows fixtures".

`grocery_pipeline.marts` lists `dashboard_summary`, `store_summary`,
`department_summary`, `exception_list` and `dim_store`, each
with `readable`, `current` and `data_through`. Every summary response
also carries its own `served_from`. A mart is current when its row in
`marts.mart_builds`, which each dbt build writes, names the newest load
id in `grocery.store_daily_metrics` as its `source_load_id`, so a date
loaded again after the last build makes the marts not current, and the
API answers that date from the landing tables until the next build.

`landing` is expected between a load and the dbt build that follows it,
and for up to 60 seconds after the build (the API keeps a landing answer
that long). It is also expected on the first day after a release that
adds a mart, until the first build creates it. When it
persists after a daily run finished:

1. **Run the daily job.** Actions, daily-pipeline, Run workflow, with no
   dates. With nothing missing it loads nothing, rebuilds the marts and
   refreshes the pages. If its "Build the dbt marts" step fails, the log
   names the model or test.
2. **Check the grants on the marts.** In `/health`, a mart with
   `readable: false` that the build created is a grant problem (a mart
   that does not exist yet reads the same way). With the direct URL in
   `DATABASE_URL`, and `<read role>` the API's role (the value of
   `KS_READ_ROLE`):

   ```sql
   SELECT has_schema_privilege('<read role>', 'marts', 'USAGE');
   SELECT table_name FROM information_schema.tables
   WHERE table_schema = 'marts' AND table_type = 'BASE TABLE'
     AND NOT has_table_privilege('<read role>', format('%I.%I', table_schema, table_name), 'SELECT');
   ```

   The first must be `true` and the second must return no rows. If it
   does, `KS_READ_ROLE` is unset or names another role: fix the variable
   and run the job again, since each build grants the role every mart.
3. **Drop obsolete marts.** A mart no model builds any more is never
   rebuilt or granted, and dbt does not drop it. It does not change
   `served_from`, but nothing reads it either; drop it (next section).

## Releases that change the marts

The serving-marts release replaces `marts.store_daily_sales` and
`marts.fct_store_daily_sales` with the incremental `marts.store_day`. A
database that had them keeps them as unmaintained copies. After the first
dbt build of this release has run on Neon (merge the ETL and platform
changes, run the daily job once, and confirm `/health` says
`served_from: mart`), drop them as the owner role, the one in
`DATABASE_URL_DIRECT`; dbt created them as that role, and only their owner
can drop them. Use the direct URL, not the API's pooled one:

```sql
SELECT table_name, table_type FROM information_schema.tables
WHERE table_schema = 'marts' ORDER BY table_name;

DROP TABLE IF EXISTS marts.store_daily_sales;
DROP TABLE IF EXISTS marts.fct_store_daily_sales;
```

The first statement lists what is there (both are `BASE TABLE`, and
`store_day` is among them). The drops have no `CASCADE`, so they fail
instead of removing anything that still depends on a table. The API may be
deployed before or after this step: it does not read either table. The
earlier API release does not read them either, so the drop does not wait
for the API's deploy.

## Signed-in triage

Signed-in users of the portal can triage the flags of
`marts.exception_list`: acknowledge one, set its status, add notes, and
read an audit trail ([decision 0019](decisions/0019-signed-in-triage-on-the-portal-subdomain.md)).
Sign-in is Clerk, on `knotshore.caseykelly.dev` only, by username and
password only: no GitHub or other social sign-in, and no email or phone.
Each service documents its own part, and this section ties them
together:

- the ETL's `docs/database.md`, "Exception triage": the `triage` schema
  (revision `0008`), the role `ks_app`, the demo limits and the error
  codes;
- the API's `docs/deploy.md`, "Triage": the secret `TRIAGE_DATABASE_URL`
  and the service variables `TRIAGE_ENABLED`, `CLERK_ISSUER`,
  `CLERK_AUTHORIZED_PARTIES` and `CLERK_JWT_KEY`;
- the portal's own documentation for its Clerk settings.

### Turning triage on and off

Triage is on only when the API's Cloud Run variable `TRIAGE_ENABLED` is
`true`. Before that, these must hold, in this order:

1. The role `ks_app` exists, created by the owner with SQL (not on the
   Neon console's Roles page, where a role joins `neon_superuser`), with
   `LOGIN` and `NOBYPASSRLS`. Neon takes only a plaintext password, so
   psql's `\password` does not work there; set it with
   `ALTER ROLE ks_app PASSWORD '<password>';`.
2. The ETL's revision `0008` has run on the live database. The daily
   job's first step migrates, so this happens on the first run after the
   ETL pin moves. If `ks_app` was created after that run, the owner runs
   `SELECT triage.grant_app_role();` once.
3. The API's secret and variables are set as its `docs/deploy.md` says,
   and the API is deployed.
4. The portal's Clerk settings are set and the portal is deployed.
5. The owner's own Clerk account is a username and password account,
   made in Clerk's dashboard on the production instance (Users, Create
   user; the password needs at least 15 characters). Its user id is on
   its page in the same list (Users, then the account): it starts
   `user_`. As the owner role, the owner adds it to the main workspace
   with the analyst role, once:

   ```sql
   INSERT INTO triage.members (workspace_id, user_id, role)
   SELECT workspace_id, '<Clerk user id>', 'analyst'
   FROM triage.workspaces WHERE kind = 'main'
   ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = 'analyst';
   ```

   It reports `INSERT 0 1`. To confirm, read-only:

   ```sql
   SELECT w.kind, m.role, m.added_at
   FROM triage.members m JOIN triage.workspaces w USING (workspace_id)
   WHERE m.user_id = '<Clerk user id>';
   ```

   One row, `main` and `analyst`, is right. Every other signed-in user
   can only start a demo. The owner should not press the demo button
   while signed in as their own account: it answers that the account
   already has a workspace.
6. The secret `CLERK_SECRET_KEY` is set in the GitHub environment
   `production`, so the daily purge deletes demo users at Clerk.

To turn triage off, turn it off in both places, the portal first:

1. Set the portal's `TRIAGE_ENABLED` to `false` in Vercel and redeploy
   the portal (the portal reads it when it builds). The header's sign-in
   link, the `/triage` pages and the triage server actions then answer
   404, so no visitor can start a sign-up or a demo.
2. Set the API's `TRIAGE_ENABLED` to `false` on the Cloud Run service:
   every `/triage` route answers 404 at once.

With only the API off, the portal still shows the sign-in link and its
demo button, and a visitor can still make a sign-in account that then
gets nothing; with only the portal off, the API's routes still answer
anyone with a session token. Nothing public changes either way. The
triage rows stay in the database. The purge keeps running and keeps
removing demos as they expire.

`bash scripts/acceptance.sh` checks the whole round trip on the local
stack with a key pair it makes for each run, so no Clerk instance is
needed to test a change.

### When every visitor is signed out: a wrong secret key

What happened on Dec 23 to 25, 2026: the `CLERK_SECRET_KEY` set in the
portal's Vercel project was the abridged text that Clerk's dashboard
shows for an existing key, not the key. Clerk shows a production secret
key in full only once, when it is created. With the wrong key the
portal's sign-in check could not read any session, so every request was
treated as signed out. Sign-ups still worked, because they run in the
browser, so each press of the demo button made a Clerk account. The
demo's server action was then sent back to the sign-in page, and the page
showed only "Something went wrong starting the demo". The API and the
database never saw a request.

How to recognise it, in the browser's developer tools (Network tab, the
`POST` request to `/triage/sign-in` made by the demo button, Response
Headers):

| Header | Value with a wrong key |
|---|---|
| `x-clerk-auth-status` | `signed-out` |
| `x-clerk-auth-reason` | `unexpected-error` |

The same values show on any `/triage` page request. Share only these
headers, never the request's cookies or a screenshot of the panel: those
carry a live session token. Since the portal fix of Dec 25, 2026, the
portal's log shows an error line `triage_auth_configuration_problem` with
`auth_reason` `unexpected-error`, and each failed action a line
`triage_action_failed` with step `session`. Other reasons in that line
point the same way: `secret-key-invalid` or a `jwk-` reason is a key
from another instance, and `token-invalid-authorized-parties` is a
session minted for another address than `TRIAGE_ORIGIN`.

The fix: in Clerk's dashboard, production instance, API keys, create a
new secret key and copy it at once, set it as `CLERK_SECRET_KEY` in the
portal's Vercel project (Production), redeploy the portal, and press the
demo button once to confirm. Then delete the old key in Clerk, and set
the new key in the GitHub environment `production` too, as "Rotating the
Clerk keys" says. Delete the `demo_` accounts that the failed presses
left in Clerk's Users list.

### The purge of expired demos

After the dbt build, the step "Purge expired triage demos" runs
`scripts/daily_job.py purge-demos` with the owner's connection. It runs
`triage.purge_expired_demos()`, which deletes every demo workspace past
its expiry (with its members, triage rows, notes and audit rows) and
returns the users it left with no workspace. It takes the same lock as
`triage.start_demo`, so a user restarting a demo waits for it and is not
returned. Each user returned is then read at Clerk
(`GET https://api.clerk.com/v1/users/<id>`, with `CLERK_SECRET_KEY`) and
deleted (`DELETE` on the same address) only when it is an account the
portal's demo sign-up made: a `demo_` username of 16 hex characters and
no linked sign-in, email address or phone number. Anyone else who
started a demo, such as the owner's own account, keeps their account,
and the summary counts them as kept. The step runs on production only, logs counts and
never a user id, and cannot fail the run: a Clerk error is a warning, and
the step has `continue-on-error`. The job summary's row "Expired triage
demos" shows what it did.

| What the summary or a warning says | What it means | What to do |
|---|---|---|
| no triage schema yet | the ETL's revision `0008` has not run | nothing |
| Clerk skipped, `CLERK_SECRET_KEY` is not set | the rows were purged and the users were not deleted at Clerk | set the secret; delete the leftover users by hand (below) |
| failed N, with `HTTP 401` or `HTTP 403` in the step's log | the key is wrong, revoked or from another instance | rotate it (below), then delete the leftover users by hand |
| failed N, with `HTTP 429`, a 5xx or no answer | Clerk was busy or down after three tries | delete the leftover users by hand |
| kept N | those accounts were not made by the demo sign-up (the owner's, for example) and keep them | nothing |
| failed (see the step's log) | the database query failed; nothing was purged | nothing: the next run purges the same demos |

A user whose deletion failed is not named again: their demo is gone. To
find leftover users, compare Clerk's user list with the members the
database knows, as the owner role:

```sql
SELECT DISTINCT user_id FROM triage.members ORDER BY user_id;
```

A Clerk user who is not in that list, whose last sign-in is more than a
day old, and who is not the owner has no workspace and can be deleted in
Clerk's dashboard.

### Rotating the Clerk keys

- `CLERK_SECRET_KEY`: create a new secret key in Clerk's dashboard (API
  keys) and copy it when it is created, since Clerk shows a production
  secret key in full only then (the later display is abridged and does
  not work as a key; see "When every visitor is signed out"). Set it in
  the GitHub environment `production` and in the portal's Vercel
  project, redeploy the portal,
  then delete the old key in Clerk. Dispatch the workflow once; the
  summary's "Expired triage demos" row shows whether Clerk accepted it
  (it only reaches Clerk when a demo has expired).
- `CLERK_JWT_KEY` (the API's variable) is the instance's public key, not
  a secret. When Clerk rotates its signing key, the API reads the new key
  from the issuer's JWKS on its own, so sign-in keeps working; set the
  variable to the new PEM so that tokens are checked again without a
  network call.

### When the demo limit is reached

At most 50 demos are live at once. The 51st visitor's start answers 429
`demo_full` with `Retry-After`, and the portal asks them to try later. An
expired demo stops counting at once, before the purge removes it, so the
limit frees itself within 24 hours. To see the live demos, as the owner
role:

```sql
SELECT count(*) AS live, min(expires_at) AS next_free
FROM triage.workspaces WHERE kind = 'demo' AND expires_at > now();
```

Bot protection for sign-ups should be on (Clerk's dashboard,
production instance, Attack protection, Bot sign-up protection, with
the Smart check). If the demos come from a wave of sign-ups rather than
visitors, turn it on if it is off, or turn sign-ups off for a while
(User and authentication settings, sign-up mode Restricted); the demo
button then fails at its sign-up and says so. Ending demos early is a write to the live database
(`UPDATE triage.workspaces SET expires_at = now() WHERE kind = 'demo'
...`), so only the owner decides it. The limit itself is in the ETL's
`triage.start_demo()`, and changing it is a new ETL migration.

## Rotate a secret

Change the value at its source, then everywhere it is stored, then run
the workflow once with no dates to prove it.

- `DATABASE_URL_DIRECT`: reset the owner role's password in Neon and
  update the GitHub secret.
- `DATABASE_URL` (API): reset the read-only role's password in Neon,
  add a new version of the secret in Secret Manager, set the API
  repository's variable `DATABASE_URL_SECRET_VERSION` to its number and
  run the API's Deploy workflow (Actions, Deploy, Run workflow, from
  `main`). Not during a switch of the live chain, whose steps set the
  variable themselves.
- `FRED_API_KEY`, `BLS_API_KEY`: issue a new key with the provider and
  update the GitHub secret.
- `REVALIDATE_SECRET`: generate a new value, set it in Vercel and
  redeploy the portal, then set it in GitHub. Until both match, the
  revalidation step fails.
- The dispatch token: see "Rotate the token" under "The daily trigger".
- `CLERK_SECRET_KEY`: see "Rotating the Clerk keys" under "Signed-in
  triage".
- `DATABASE_URL_EXPORT` (environment `bigquery`): set a new password
  for `ks_export` in the Neon SQL Editor (`ALTER ROLE ks_export WITH
  PASSWORD ...`), update the secret, then dispatch the workflow; the
  export job's summary shows whether it signed in. The BigQuery side
  has no key to rotate.

## When the portal shows fixtures

Each data page has a freshness line saying where its data came from,
how far it runs and, worked out by the portal when it renders, whether
it is stale. If the API fails while a page is being rebuilt, the portal
builds it from its bundled fixtures, says so in that line, and keeps
that page for 300 seconds before trying the API again; otherwise the
static data pages re-render every hour from cached API results. The
portal never serves the previous cached copy after the cache is cleared,
which is why the revalidate route refuses while the API is down, serving
fixtures or mid-run, and why the job requests and checks each page right
after a revalidation, and reads a page that came back from the fixtures
again once the portal renders it anew. To recover, fix the API, then run
the workflow by hand with no dates: it clears the cache and rebuilds
every listed page.

## Deploying the portal during an API outage

The portal's Vercel build wakes the API first: it asks `/health` every
2 seconds for at most 60 seconds, and says in the build log why when it
gives up. After `next build` it reads every prerendered data page, and a
production build in which any page was built from fixtures fails with
the pages named ("N of M prerendered data pages were built from
fixtures, not the database"). The deployment already live stays live.
The portal's README describes both steps ("The Vercel build").

Usually, wait: fix the API (see "When a run fails" and the API's logs),
then redeploy the portal from Vercel.

To publish a portal change during a real outage anyway:

1. In the portal's Vercel project, set `PUBLISH_FIXTURE_PAGES` to `true`
   for the Production environment. Only exactly `true` turns it on; the
   build log reports any other value as off.
2. Redeploy. The build log says "PUBLISH_FIXTURE_PAGES is true, so this
   production build publishes N of M data pages built from fixtures
   instead of the database" and names them. Each page says on the page
   that it shows the portal's copy.
3. The portal's deploy check fails for this deployment and opens the
   issue "Production deploy has pages built from fixtures". That is
   expected.
4. Once the API serves the database again, delete the variable in
   Vercel. Then either run the daily workflow by hand with no dates,
   which revalidates and checks every page, or let the pages recover on
   their own: Next renders a fixture page from the API again on its
   first visit after 5 minutes. Close the issue once the pages show the
   database.

### When the portal's deploy check fails

The portal repository's `deploy-check` workflow runs after each
successful production deployment and reads every prerendered data page
at `PORTAL_URL` once, without revalidating. Its log lists each page and
what it says it was built from. A page built from fixtures there means
the deployment was published with `PUBLISH_FIXTURE_PAGES` on, or a page
fell back after the build. Fix the API if it is down, then run the
daily workflow by hand with no dates. A page that answers an error or
has no freshness element is a portal fault: look at the portal's
runtime logs in Vercel.

## The simulator's calendar

The simulator's calendar ends at 2030-12-31, so the job can generate
business dates through then and no later; `daily_job.py generate`
refuses a later date by name. Running past it needs a longer calendar in
the simulator and a new pin.

## The local stack stops at sim-engine with "holds date folders but its manifest.json is missing or unreadable"

That sim service's volume (`sim-output` for seed 42, `sim-output-seed43`
for the holdout) has date folders but lost the manifest that says which
chain, seed and realism source made them, so the sim refuses to add to
it (exit 2). Remove that volume (`docker volume rm
knot-shore-platform_sim-output`, or `docker compose down -v` for all of
them) and start the stack again, or, if the folders are known to be
right, run that service's `init` and `backfill` once by hand with
`--rebuild-manifest`. Nothing else in this repository runs the sim on a
folder it did not just create.

## Re-enable a paused schedule

GitHub disables a public repository's scheduled workflows after 60 days
without repository activity, and the daily job's own runs do not count
as activity: it commits nothing. The dispatch alert ("Alerts") emails
the owner when it happens, since the dispatch then fails with 422. The
other signs are that the Actions tab shows daily-pipeline
as disabled and no new runs, the API's `/freshness` shows `stale: true`
once the data is more than two days old, and the portal's freshness
line says the data is stale.

A disabled workflow cannot be dispatched either, so the Cloud Scheduler
job's attempts fail too (its last attempt shows a code; the log shows
GitHub's 422).

To keep it running, push a commit or merge a pull request at least
once every 60 days. The next deadline is 60 days after the last commit
on `main`:

```bash
date -d "$(git log -1 --format=%cs origin/main) + 60 days" +%F
```

To turn it back on: Actions, daily-pipeline, Enable
workflow (or `gh workflow enable daily-pipeline.yml`). Then run the
workflow once with no dates; it loads every day missed while the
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
empty database, one run with `start` 2024-01-01 and `end` yesterday
(knot-shore), or setup step 2 and one run with no dates (reference-8),
reproduces every value (only `load_id` differs), because the sim and the
ETL are deterministic. The run history in
`ops.pipeline_runs` and the macro series are not rebuilt that way; the
next macro refresh reloads the series from FRED, BLS and USDA ERS.
