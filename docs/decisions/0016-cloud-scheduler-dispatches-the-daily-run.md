# 0016. Cloud Scheduler dispatches the daily run; GitHub's cron is the backup

Status: accepted. Builds on [0009](0009-daily-pipeline-design.md) and the hosting in [0008](0008-hosting-on-free-tiers.md).

## Context

The daily pipeline is a GitHub Actions workflow, started by its own `schedule` crons at 11:23 and 15:47 UTC. GitHub starts scheduled workflows on a best-effort basis: a run can start hours after its cron time or not at all, and nothing tells the repository. On this repository a second daily firing was added on 2026-12-03 so that a dropped run would not cost the day, and on 2026-12-04 a scheduled run started at 22:44 UTC, almost seven hours after the later of the two cron times. The portal's data line then shows yesterday as missing for most of the day, and the job's own timing (when the pages are refreshed, when the macro streak is judged) follows GitHub's queue instead of the clock.

The workflow already accepts a `workflow_dispatch`, and a dispatch is a plain HTTPS POST to GitHub's API, which GitHub starts at once. What is needed is something that sends that POST at a fixed time and retries when GitHub does not answer.

## Decision

A Google Cloud Scheduler HTTP job in the project that already hosts the API sends the dispatch every day at 10:07 UTC:

- `POST https://api.github.com/repos/Caseykelly87/knot-shore-platform/actions/workflows/daily-pipeline.yml/dispatches` with the body `{"ref":"main","inputs":{"trigger":"cloud-scheduler"}}` and the headers `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json` and `Authorization: Bearer <token>`.
- Region `us-central1`, time zone UTC, a 60-second attempt deadline and up to 5 retries with backoff from 60 to 480 seconds, all within an hour.
- The token is a fine-grained personal access token limited to this one repository with only the Actions permission (read and write) and an expiry date. The runbook gives the rotation steps; the exact settings and dates are kept in the owner's private notes.
- `scripts/setup_cloud_scheduler.sh` creates the job or updates it in place, so the token is rotated by running it again.
- One GitHub cron, at 11:23 UTC, stays as the backup (the 15:47 one was dropped: Cloud Scheduler retries a failed attempt five times within the hour, so a second backup added runs, not cover). The job fills every missing date and the workflow's concurrency group runs one at a time, so a cron run after the dispatched one loads nothing; it then skips the dbt build and the warm-up when the API already serves its target date, the dispatched run succeeded and every mart is current, and checks the pages; after a failed dispatched run it builds and warms in full.
- Every run names its trigger (`cloud-scheduler`, `github-schedule` or `manual`), in the job summary and in `ops.pipeline_runs.trigger`, so which path started a day's load is a query, not a guess.

## Alternatives considered

- **Only GitHub's cron.** No new service and no token, but the start time is whatever GitHub's queue allows, which is the problem.
- **cron-job.org or a similar free web cron.** The same POST from a third party: one more account outside the two clouds already in use, and the token stored with a service the project has no other reason to trust.
- **A Cloud Run job, started by Cloud Scheduler, that reads the token from Secret Manager.** The token would never sit in the scheduler job's configuration, but it adds a container image, a service account with secret access and a deploy step, for a request that needs no code.

## Consequences

- The token is stored in one place, the scheduler job's `Authorization` header. Anyone who can view the job's full configuration in the project (the project's owners and editors, or a role with `cloudscheduler.jobs.get`) can read it. The project has one owner, the token can do nothing outside this repository's Actions (where it can start, re-run, cancel and delete runs), and it expires.
- Getting it there must not leave copies. The setup script reads it with a hidden prompt and hands it to gcloud and curl through files in a private temporary folder that is removed however the script ends, so it is never printed or on a command line. gcloud writes every argument of each command, the headers read from such a file included, to its own log folder in plain text, so the script turns gcloud's file logging (and debug and HTTP output) off for every call it makes. Anyone who ran a version of the script without that must search gcloud's log folder for the token and rotate it if found (runbook, "Set up or change the job").
- The token expires. A dispatch with an expired token gets 401, the scheduler job records the failure, a Cloud Monitoring alert on the job's error log entries emails the owner (`scripts/setup_scheduler_alert.sh`), and the GitHub cron still runs the day; the runbook says how to rotate before the expiry date.
- A workflow GitHub has disabled (after 60 days without repository activity) cannot be dispatched either, so the scheduler does not remove the need to keep the repository active. The dispatch then fails with 422, which the same alert reports.
- Two runs on most days (the dispatched one and the cron backup) use a few more free Actions minutes; the second finds nothing to load and skips the build and the warm-up.
