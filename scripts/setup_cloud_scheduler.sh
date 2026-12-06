#!/usr/bin/env bash
# Creates, or updates, the Google Cloud Scheduler job that starts the
# daily pipeline: every day at 10:07 UTC it sends GitHub the
# workflow_dispatch request for .github/workflows/daily-pipeline.yml on
# main with the input trigger=cloud-scheduler. The workflow's own cron
# stays as the backup; the job fills every missing date, so two runs on
# one day are harmless. docs/runbook.md, "The daily trigger", covers the
# token, rotation and pausing; docs/decisions/0016 says why.
#
# Run it from Git Bash (Windows) or any bash, with gcloud installed and
# signed in to the project's owner account:
#
#   bash scripts/setup_cloud_scheduler.sh [--project ID] [--location REGION] [--run-now]
#
# It runs gcloud, curl and (under Git Bash) cygpath from PATH. The
# settings KS_GCLOUD_BIN, KS_CURL_BIN and KS_CYGPATH_BIN name other
# programs in their place; the tests use them for stand-ins.
#
# It asks for the fine-grained GitHub token with a hidden prompt. The
# token ends up in one place, the scheduler job's Authorization header,
# which anyone who can view the job's configuration in the project can
# read. On the way it is never printed, never on a command line and never
# in a log: gcloud reads it from a flags file and curl from a header
# file, both in a private temporary folder (mode 700, files 600) that is
# removed however the script ends, and gcloud's own file logging, which
# would write every argument read from the flags file to its log folder,
# is turned off for every gcloud call here. Run it again to change the
# job or to rotate the token; it updates the job in place.
#
# Run it only once the workflow on main has the trigger input (the
# platform release that adds Cloud Scheduler): GitHub refuses a dispatch
# with an input the workflow does not declare (422). The script checks
# main's workflow first and stops if the input is missing.
#
# --run-now  after the job is set up, run it once (one real dispatch, so
#            one real pipeline run) to check the whole path. It waits up
#            to 90 s for Cloud Scheduler's attempt; exits 1 if the
#            attempt failed, 3 if no attempt was recorded in that time.

# A shell trace (bash -x) would print the token as commands expand it.
set +x
set -euo pipefail

# Git Bash converts arguments that look like Unix paths (they start
# with /) when it starts a native Windows program. gcloud in Git Bash is
# the SDK's bash wrapper, which passes its own /c/Users/... path to a
# native python and needs that conversion, so it stays on: if the
# owner's shell turned it off, it is turned back on here. Nothing the
# script itself passes starts with /: every file path given to curl or
# gcloud is already converted by native_path (C:/..., left alone by Git
# Bash), and the URLs, headers and gcloud flags contain no such paths.
unset MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL

# gcloud logs each command's arguments, the headers read from the flags
# file included, to its log folder (~/.config/gcloud/logs, or
# %APPDATA%\gcloud\logs on Windows) at debug level, and prints them to the
# console at debug verbosity; HTTP logging would print the request. All
# three are off for every gcloud call this script makes, whatever the
# owner's gcloud configuration says.
export CLOUDSDK_CORE_DISABLE_FILE_LOGGING=1
export CLOUDSDK_CORE_VERBOSITY=warning
export CLOUDSDK_CORE_LOG_HTTP=false

JOB=daily-pipeline-dispatch
LOCATION=us-central1
PROJECT=
RUN_NOW=false
REPO=Caseykelly87/knot-shore-platform
WORKFLOW=daily-pipeline.yml
DISPATCH_URL="https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW/dispatches"
WORKFLOW_URL="https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW"
# The workflow file on main, public, read without the token (a token with
# only the Actions permission cannot read repository contents).
WORKFLOW_FILE_URL="https://raw.githubusercontent.com/$REPO/main/.github/workflows/$WORKFLOW"
SCHEDULE="7 10 * * *"
TIME_ZONE=Etc/UTC
API_VERSION=2022-11-28
# GitHub answers a dispatch at once (204); a minute covers a slow answer.
# A failed attempt is retried up to 5 times, after 60 s, 120 s, 240 s,
# 480 s and 480 s, all within an hour and long before the cron backup.
ATTEMPT_DEADLINE=60s
MAX_RETRY_ATTEMPTS=5
MIN_BACKOFF=60s
MAX_BACKOFF=480s
MAX_DOUBLINGS=3
MAX_RETRY_DURATION=3600s

usage() {
  cat <<'USAGE'
Usage: bash scripts/setup_cloud_scheduler.sh [--project ID] [--location REGION] [--run-now]

  --project ID       Google Cloud project (default: gcloud config get-value project)
  --location REGION  Cloud Scheduler region (default: us-central1)
  --run-now          after setting the job up, run it once (one real pipeline run)
USAGE
}

while [ $# -gt 0 ]; do
  case $1 in
    --project) PROJECT=${2:?--project needs a value}; shift 2 ;;
    --location) LOCATION=${2:?--location needs a value}; shift 2 ;;
    --run-now) RUN_NOW=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

fail() { echo "setup_cloud_scheduler: $*" >&2; exit 1; }

# The programs, from PATH unless these settings name others. The tests
# point them at stand-ins and keep the real ones off PATH, so no test
# can reach GitHub or Google.
GCLOUD=${KS_GCLOUD_BIN:-gcloud}
CURL=${KS_CURL_BIN:-curl}
CYGPATH=${KS_CYGPATH_BIN:-cygpath}

# require NAME PROGRAM SETTING: stop unless PROGRAM can be run.
require() {
  command -v "$2" >/dev/null && return
  if [ "$2" = "$1" ]; then fail "$1 is not on PATH"; fi
  fail "$3 names $2, which cannot be run"
}
require gcloud "$GCLOUD" KS_GCLOUD_BIN
require curl "$CURL" KS_CURL_BIN

# A path a native Windows program (gcloud, Git for Windows' curl) can
# open: under Git Bash, cygpath -m gives the drive-letter form with
# forward slashes (C:/Users/.../Temp/...), which both accept; elsewhere
# the path is used as it is. Every file path passed to curl or gcloud
# goes through this; bash itself keeps using the plain path.
native_path() {
  if command -v "$CYGPATH" >/dev/null; then "$CYGPATH" -m "$1"; else printf '%s\n' "$1"; fi
}

umask 077
TMP=$(mktemp -d)
chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT
trap 'exit 130' INT TERM HUP

if [ -z "$PROJECT" ]; then
  if PROJECT=$("$GCLOUD" config get-value project 2>"$TMP/gcloud.err"); then
    PROJECT=${PROJECT//$'\r'/}
  else
    rc=$?
    cat "$TMP/gcloud.err" >&2
    fail "gcloud could not read the default project (exit $rc); pass --project ID (for example --project knot-shore), or run gcloud config set project ID"
  fi
fi
[ -n "$PROJECT" ] || fail "no project: gcloud's configuration has no default project; pass --project ID, or run gcloud config set project ID"
echo "Project $PROJECT, location $LOCATION, job $JOB"

# The dispatch sends the input trigger=cloud-scheduler; a workflow on
# main that does not declare it makes GitHub answer 422 every day.
echo "Checking that the workflow on main takes the trigger input"
if "$CURL" -fsS --max-time 30 -o "$(native_path "$TMP/workflow.yml")" "$WORKFLOW_FILE_URL"; then
  grep -Eq '^      trigger:[[:space:]]*$' "$TMP/workflow.yml" \
    || fail "the workflow on main has no trigger input yet, so GitHub would refuse every dispatch (422). Merge the platform release that adds it to main first (docs/runbook.md, The daily trigger)."
  echo "  it does"
else
  echo "setup_cloud_scheduler: warning: could not read the workflow on main ($WORKFLOW_FILE_URL); make sure it has the trigger input before relying on the job" >&2
fi

TOKEN=
read -rsp "Fine-grained GitHub token for $REPO (input hidden): " TOKEN
echo
TOKEN=${TOKEN//$'\r'/}
case $TOKEN in
  github_pat_*) ;;
  "") fail "no token entered" ;;
  *) fail "expected a fine-grained token (starts with github_pat_); see docs/runbook.md, The daily trigger" ;;
esac
# Only these characters, so the token can sit in a YAML file unquoted.
[[ $TOKEN =~ ^github_pat_[A-Za-z0-9_]+$ ]] || fail "the token has characters a GitHub token does not have"

# The header for curl, and the job's settings for gcloud, both holding the
# token, both only in the private folder (umask 077 above).
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$TMP/auth-header"

echo "Checking that the token can read the daily-pipeline workflow"
# curl's own error goes to a file so the message below can include it;
# with -sS it holds curl's error line only, never the request's headers.
# The response body goes to a file in the private folder rather than
# /dev/null, a name a native Windows curl is not sure to understand.
if status=$("$CURL" -sS -o "$(native_path "$TMP/discard")" -w '%{http_code}' \
    -H @"$(native_path "$TMP/auth-header")" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: $API_VERSION" \
    "$WORKFLOW_URL" 2>"$TMP/curl.err"); then
  :
else
  rc=$?
  fail "could not reach api.github.com (curl exit $rc): $(tr -d '\r' < "$TMP/curl.err")"
fi
case $status in
  200) echo "  the token can see $WORKFLOW" ;;
  401) fail "GitHub refused the token (401): mistyped, expired or revoked" ;;
  403|404) fail "the token cannot see $REPO's workflows ($status): give it access to that repository with Actions read and write" ;;
  *) fail "GitHub answered $status for $WORKFLOW_URL" ;;
esac

printf '{"ref":"main","inputs":{"trigger":"cloud-scheduler"}}' > "$TMP/body.json"

# write_flags <headers flag>: the job's settings as a gcloud flags file.
# create takes --headers; update takes --update-headers, which adds or
# replaces these four headers (the token included) and keeps any other
# header the job has (it has none but these).
write_flags() {
  cat > "$TMP/flags.yaml" <<YAML
--location: $LOCATION
--project: $PROJECT
--schedule: "$SCHEDULE"
--time-zone: $TIME_ZONE
--uri: $DISPATCH_URL
--http-method: POST
--message-body-from-file: '$(native_path "$TMP/body.json")'
--attempt-deadline: $ATTEMPT_DEADLINE
--max-retry-attempts: $MAX_RETRY_ATTEMPTS
--max-retry-duration: $MAX_RETRY_DURATION
--min-backoff: $MIN_BACKOFF
--max-backoff: $MAX_BACKOFF
--max-doublings: $MAX_DOUBLINGS
--description: "Starts the daily pipeline on GitHub (workflow_dispatch, trigger=cloud-scheduler)"
$1:
  Accept: application/vnd.github+json
  X-GitHub-Api-Version: "$API_VERSION"
  Content-Type: application/json
  Authorization: Bearer $TOKEN
YAML
}

enabled=$("$GCLOUD" services list --enabled --project "$PROJECT" \
  --filter="config.name=cloudscheduler.googleapis.com" --format="value(config.name)" | tr -d '\r')
if [ -z "$enabled" ]; then
  echo "Enabling the Cloud Scheduler API"
  "$GCLOUD" services enable cloudscheduler.googleapis.com --project "$PROJECT"
fi

# --format=none: the command would otherwise print the job, headers and all.
if "$GCLOUD" scheduler jobs describe "$JOB" --location "$LOCATION" --project "$PROJECT" \
    --format="value(name)" >/dev/null 2>&1; then
  echo "Updating the job"
  write_flags --update-headers
  "$GCLOUD" scheduler jobs update http "$JOB" --flags-file="$(native_path "$TMP/flags.yaml")" --format=none
else
  echo "Creating the job"
  write_flags --headers
  "$GCLOUD" scheduler jobs create http "$JOB" --flags-file="$(native_path "$TMP/flags.yaml")" --format=none
fi
rm -f "$TMP/flags.yaml" "$TMP/auth-header"
TOKEN=

# Only these fields: a plain describe would print the Authorization header.
show() {
  "$GCLOUD" scheduler jobs describe "$JOB" --location "$LOCATION" --project "$PROJECT" \
    --format="$1" | tr -d '\r'
}
echo "Job: $(show 'value(state)') (ENABLED runs on schedule, PAUSED does not)"
echo "Schedule: $(show 'value(schedule)') $(show 'value(timeZone)')"
echo "Next run: $(show 'value(scheduleTime)')"

# --run-now: jobs run only asks Cloud Scheduler to make an attempt soon,
# and until it has, the job's status is not about this run (the owner
# saw -1 after 15 s, with the dispatch accepted moments later). So the
# script waits for a lastAttemptTime other than the one before the run,
# reading it every RUN_NOW_POLL_SECONDS for at most RUN_NOW_WAIT_SECONDS,
# and only then reads the attempt's result code.
RUN_NOW_WAIT_SECONDS=90
RUN_NOW_POLL_SECONDS=5
if [ "$RUN_NOW" = true ]; then
  before=$(show 'value(lastAttemptTime)')
  echo "Running the job once now"
  "$GCLOUD" scheduler jobs run "$JOB" --location "$LOCATION" --project "$PROJECT"
  attempt=
  waited=0
  while [ "$waited" -lt "$RUN_NOW_WAIT_SECONDS" ]; do
    sleep "$RUN_NOW_POLL_SECONDS"
    waited=$((waited + RUN_NOW_POLL_SECONDS))
    now=$(show 'value(lastAttemptTime)')
    if [ -n "$now" ] && [ "$now" != "$before" ]; then
      attempt=$now
      break
    fi
  done
  if [ -z "$attempt" ]; then
    echo "setup_cloud_scheduler: no attempt recorded within $RUN_NOW_WAIT_SECONDS s of jobs run, so the result is not known yet. The job is set up. Check again in a minute (docs/runbook.md, Check that GitHub received a dispatch)." >&2
    exit 3
  fi
  code=$(show 'value(status.code)')
  case ${code:-0} in
    0)
      echo "Last attempt: $attempt, accepted by GitHub (no error code)"
      echo "Check https://github.com/$REPO/actions/workflows/$WORKFLOW for a run with event workflow_dispatch; its summary says Trigger cloud-scheduler." ;;
    *) fail "the attempt failed (code $code) at $attempt; the HTTP status is in the job's log (docs/runbook.md, Check that GitHub received a dispatch)" ;;
  esac
fi
