#!/usr/bin/env bash
# Rehearses the daily job inside the compose stack: the same steps the
# scheduled workflow runs (scripts/daily_job.py), for business dates
# after the frozen window instead of "yesterday", with the incremental
# dbt build after each load, then a re-run of the last date and its
# build, a count of flags on the store-days the sim left clean, and the
# API wake-up, portal revalidation and check the workflow ends with.
# The compose daily service runs it once the dbt marts exist for the
# frozen window and the portal is up; scripts/acceptance.sh reads the
# lines that start with "rehearsal" and "mart check".
#
# Between a load and the build that follows it the API must answer from
# the landing tables (the marts are behind), and after the build from the
# marts; scripts/check_mart_matches_landing.py asks the api and
# api-landing instances at each point and compares their figures.
#
# Needs DATABASE_URL, API_BASE_URL, LANDING_API_URL, PORTAL_URL,
# REVALIDATE_SECRET and KS_READ_ROLE (set by compose.yml), and
# SIM_PYTHON, ETL_DIR, ETL_PYTHON and DBT_PYTHON (set by
# docker/daily.Dockerfile).
set -euo pipefail

THROUGH=${REHEARSAL_THROUGH:-2026-01-03}
job() { "$ETL_PYTHON" "$(dirname "$0")/daily_job.py" "$@"; }
field() { "$ETL_PYTHON" -c 'import json, sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$@"; }

# build_marts <label>: the workflow's dbt step, incremental (no
# --full-refresh), with its duration and dbt's own summary line. Output
# goes to a file and is printed only if the build fails.
build_marts() {
  local label=$1 started=$SECONDS log
  log=$(mktemp)
  if ! (cd "$ETL_DIR/warehouse" && "$DBT_PYTHON" run_dbt.py build) >"$log" 2>&1; then
    cat "$log"
    echo "rehearsal: dbt build $label failed"
    exit 1
  fi
  echo "rehearsal dbt build $label: $((SECONDS - started)) s, $(grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' "$log" | tail -n 1)"
}

# mart_check <label> <mart|landing>: the same summary requests to the api
# and to api-landing, which must agree and must say where they read from.
mart_check() {
  "$ETL_PYTHON" "$(dirname "$0")/check_mart_matches_landing.py" \
    --mart-url "$API_BASE_URL" --landing-url "$LANDING_API_URL" \
    --through "$THROUGH" --expect-source "$2" --label "$1"
}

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
mart_check "after the load, before the build" landing
build_marts "after the load"
mart_check "after the load and the build" mart

echo "rehearsal counts before re-run: $(job counts)"
echo "rehearsal step: re-run $end"
job replace --output "$out" --start "$end" --end "$end"
echo "rehearsal counts after re-run: $(job counts)"
mart_check "after the re-run, before the build" landing
build_marts "after the re-run"
mart_check "after the re-run and the build" mart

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
