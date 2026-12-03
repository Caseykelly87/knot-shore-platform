#!/usr/bin/env bash
# Rehearses the daily job inside the compose stack: the same steps the
# scheduled workflow runs (scripts/daily_job.py), for business dates
# after the frozen window instead of "yesterday", then a re-run of the
# last date, a count of flags on the store-days the sim left clean, and
# the API wake-up, portal revalidation and check the workflow ends with.
# The compose daily service runs it after the ETL has loaded 2024-01-01
# to 2025-12-31 and the portal is up; scripts/acceptance.sh reads the
# lines that start with "rehearsal".
#
# Needs DATABASE_URL, API_BASE_URL, PORTAL_URL and REVALIDATE_SECRET
# (set by compose.yml), and SIM_PYTHON, ETL_DIR and ETL_PYTHON (set by
# docker/daily.Dockerfile).
set -euo pipefail

THROUGH=${REHEARSAL_THROUGH:-2026-01-03}
job() { "$ETL_PYTHON" "$(dirname "$0")/daily_job.py" "$@"; }
field() { "$ETL_PYTHON" -c 'import json, sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$@"; }

echo "rehearsal step: migrate"
job migrate

plan=$(job plan --through "$THROUGH")
echo "rehearsal plan: $plan"
start=$(field "$plan" start)
end=$(field "$plan" end)
[ "$(field "$plan" days)" -gt 0 ] || { echo "rehearsal: nothing pending through $THROUGH; was the frozen window loaded?"; exit 1; }

# A fresh folder each run, as in the workflow.
out=$(mktemp -d)/sim-output
echo "rehearsal step: generate $start..$end"
job generate --start "$start" --end "$end" --output "$out"

echo "rehearsal step: load through $THROUGH"
job load --output "$out" --through "$THROUGH"

echo "rehearsal counts before re-run: $(job counts)"
echo "rehearsal step: re-run $end"
job replace --output "$out" --start "$end" --end "$end"
echo "rehearsal counts after re-run: $(job counts)"

echo "rehearsal plan after: $(job plan --through "$THROUGH")"
echo "rehearsal step: load again (nothing to do)"
job load --output "$out" --through "$THROUGH"

# The thresholds in force from 2026-01-01 were fitted so that clean
# store-days stay inside the bands; this counts any that do not.
echo "rehearsal clean-day flags: $(job clean-day-flags --output "$out" --start "$start" --end "$end")"

echo "rehearsal step: wake the API, revalidate the portal and warm its pages, check both"
job warm --api-url "$API_BASE_URL"
job revalidate --portal-url "$PORTAL_URL" --through "$THROUGH"
job verify --api-url "$API_BASE_URL" --portal-url "$PORTAL_URL" --through "$THROUGH"
echo "rehearsal status: $(job status)"
# The rehearsal loads without the macro refresh, so this reads the run
# log and finds no refresh to judge; it proves the query runs.
macro=$(job macro-check)
echo "rehearsal macro check: $macro"
