#!/usr/bin/env bash
# Creates, or updates, the Cloud Monitoring alert that emails the owner
# when an attempt of the Cloud Scheduler job daily-pipeline-dispatch
# (scripts/setup_cloud_scheduler.sh) fails: GitHub answered the dispatch
# with something other than 2xx. That is how the two silent failures show
# up: a workflow GitHub disabled after 60 days without a commit answers
# 422, and an expired or revoked token answers 401. A failed workflow run
# is reported by the workflow itself (docs/runbook.md, Alerts).
#
# Run it from Git Bash (Windows) or any bash, with gcloud installed and
# signed in to the project's owner account:
#
#   bash scripts/setup_scheduler_alert.sh --email ADDRESS [--project ID] [--location REGION]
#   bash scripts/setup_scheduler_alert.sh --channel projects/ID/notificationChannels/N [...]
#
# --email creates an email notification channel first, which needs
# gcloud's beta component (gcloud components install beta); --channel
# uses one made in the console (Monitoring, Alerting, Edit notification
# channels). Run it again to change the policy: it updates the policy
# with the same display name in place.
#
# The alert is log-based: it fires on a Cloud Scheduler log entry for
# the job with severity ERROR (Cloud Scheduler writes one per failed
# attempt), at most one email an hour, and closes itself after a day.
# It runs gcloud and (under Git Bash) cygpath from PATH; KS_GCLOUD_BIN
# and KS_CYGPATH_BIN name other programs, as the tests do.
set -euo pipefail
unset MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL
export CLOUDSDK_CORE_DISABLE_FILE_LOGGING=1

JOB=daily-pipeline-dispatch
LOCATION=us-central1
PROJECT=
EMAIL=
CHANNEL=
POLICY_NAME="Daily pipeline dispatch failed"

usage() {
  cat <<'USAGE'
Usage: bash scripts/setup_scheduler_alert.sh (--email ADDRESS | --channel NAME) [--project ID] [--location REGION]

  --email ADDRESS    create an email notification channel for ADDRESS (needs gcloud beta)
  --channel NAME     use this notification channel (projects/ID/notificationChannels/N)
  --project ID       Google Cloud project (default: gcloud config get-value project)
  --location REGION  the Cloud Scheduler job's region (default: us-central1)
USAGE
}

while [ $# -gt 0 ]; do
  case $1 in
    --email) EMAIL=${2:?--email needs a value}; shift 2 ;;
    --channel) CHANNEL=${2:?--channel needs a value}; shift 2 ;;
    --project) PROJECT=${2:?--project needs a value}; shift 2 ;;
    --location) LOCATION=${2:?--location needs a value}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

fail() { echo "setup_scheduler_alert: $*" >&2; exit 1; }

if [ -n "$EMAIL" ] && [ -n "$CHANNEL" ]; then fail "give --email or --channel, not both"; fi
if [ -z "$EMAIL" ] && [ -z "$CHANNEL" ]; then usage >&2; exit 2; fi
case $EMAIL in ""|?*@?*.?*) ;; *) fail "--email $EMAIL is not an email address" ;; esac
case $CHANNEL in
  *[!A-Za-z0-9/_-]*) fail "--channel must look like projects/ID/notificationChannels/N" ;;
  ""|projects/*/notificationChannels/*) ;;
  *) fail "--channel must look like projects/ID/notificationChannels/N" ;;
esac
case $LOCATION in *[!a-z0-9-]*|"") fail "--location $LOCATION is not a region name" ;; esac

GCLOUD=${KS_GCLOUD_BIN:-gcloud}
CYGPATH=${KS_CYGPATH_BIN:-cygpath}
if ! command -v "$GCLOUD" >/dev/null; then
  if [ "$GCLOUD" = gcloud ]; then fail "gcloud is not on PATH"; fi
  fail "KS_GCLOUD_BIN names $GCLOUD, which cannot be run"
fi
native_path() {
  if command -v "$CYGPATH" >/dev/null; then "$CYGPATH" -m "$1"; else printf '%s\n' "$1"; fi
}

if [ -z "$PROJECT" ]; then
  PROJECT=$("$GCLOUD" config get-value project) || fail "gcloud could not read the default project; pass --project ID"
  PROJECT=${PROJECT//$'\r'/}
fi
case $PROJECT in *[!a-z0-9-]*|"") fail "no usable project ('$PROJECT'); pass --project ID" ;; esac

umask 077
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
trap 'exit 130' INT TERM HUP

if [ -n "$EMAIL" ]; then
  echo "Creating an email notification channel"
  CHANNEL=$("$GCLOUD" beta monitoring channels create --project "$PROJECT" \
    --display-name "Daily pipeline owner" --type email \
    --channel-labels "email_address=$EMAIL" --format 'value(name)') \
    || fail "could not create the email channel (is gcloud's beta component installed?)"
  CHANNEL=${CHANNEL//$'\r'/}
  case $CHANNEL in
    projects/*/notificationChannels/*) ;;
    *) fail "gcloud did not name the new channel (got '$CHANNEL')" ;;
  esac
fi

# One Cloud Scheduler log entry per attempt; a failed one has severity
# ERROR and names the HTTP status GitHub answered.
FILTER="resource.type=\"cloud_scheduler_job\" AND resource.labels.job_id=\"$JOB\" AND resource.labels.location=\"$LOCATION\" AND severity>=ERROR"

cat > "$TMP/policy.json" <<JSON
{
  "displayName": "$POLICY_NAME",
  "documentation": {
    "mimeType": "text/markdown",
    "content": "Cloud Scheduler's dispatch of the daily pipeline failed. 422: GitHub disabled the workflow (60 days without a commit) or main lacks the trigger input. 401 or 403: the token expired or was revoked. See docs/runbook.md in knot-shore-platform, Alerts."
  },
  "combiner": "OR",
  "conditions": [
    {
      "displayName": "An attempt of $JOB failed",
      "conditionMatchedLog": { "filter": $(printf '%s' "$FILTER" | sed 's/\\/\\\\/g; s/"/\\"/g; s/^/"/; s/$/"/') }
    }
  ],
  "alertStrategy": {
    "notificationRateLimit": { "period": "3600s" },
    "autoClose": "86400s"
  },
  "notificationChannels": ["$CHANNEL"]
}
JSON

existing=$("$GCLOUD" monitoring policies list --project "$PROJECT" \
  --filter "displayName=\"$POLICY_NAME\"" --format 'value(name)') \
  || fail "could not list the project's alert policies"
existing=${existing//$'\r'/}
case $existing in
  *$'\n'*) fail "more than one policy is named '$POLICY_NAME'; delete the extra ones first" ;;
  "")
    echo "Creating the alert policy '$POLICY_NAME'"
    "$GCLOUD" monitoring policies create --project "$PROJECT" \
      --policy-from-file "$(native_path "$TMP/policy.json")" --format none \
      || fail "could not create the alert policy" ;;
  *)
    echo "Updating the alert policy $existing"
    "$GCLOUD" monitoring policies update "$existing" --project "$PROJECT" \
      --policy-from-file "$(native_path "$TMP/policy.json")" --format none \
      || fail "could not update the alert policy" ;;
esac
echo "Done: a failed attempt of $JOB ($LOCATION) emails the channel $CHANNEL."
echo "Check the log filter matches the job's attempts:"
echo "  gcloud logging read 'resource.type=\"cloud_scheduler_job\" AND resource.labels.job_id=\"$JOB\"' --project $PROJECT --limit 3"
