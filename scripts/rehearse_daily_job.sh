#!/usr/bin/env bash
# Rehearses the daily job inside the compose stack: the same steps the
# scheduled workflow runs (scripts/daily_job.py), for business dates
# after the frozen window instead of "yesterday", with the incremental
# dbt build after each load, then a re-run of the last date and its
# build, a count of flags on the store-days the sim left clean, a load of
# an existing date again with a raised figure (served from landing with
# the new total until the build, then from the marts) and its restore,
# and the API wake-up, portal revalidation and check the workflow ends with.
# The chain is KS_CHAIN, as in the workflow. A store whose open date falls
# in the rehearsal's dates (knot-shore's store 25 in the stack's short
# knot-shore mode) must be absent from the API and the portal before the
# load and listed, warmed and checked after it, and the trade areas must
# count only the stores the API lists.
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
# REVALIDATE_SECRET, KS_READ_ROLE and KS_CHAIN (set by compose.yml;
# KS_DBT_VARS too in the short knot-shore mode), and
# SIM_PYTHON, ETL_DIR, ETL_PYTHON and DBT_PYTHON (set by
# docker/daily.Dockerfile).
set -euo pipefail

THROUGH=${REHEARSAL_THROUGH:-2026-01-03}
: "${KS_CHAIN:?KS_CHAIN names the chain to rehearse}"
# Every load in the rehearsal names its trigger, as the workflow's do.
export KS_RUN_TRIGGER=compose-rehearsal
job() { "$ETL_PYTHON" "$(dirname "$0")/daily_job.py" "$@"; }
field() { "$ETL_PYTHON" -c 'import json, sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$@"; }

# build_marts <label>: the workflow's dbt step, incremental (no
# --full-refresh) and under the ETL's run lock, with its duration and
# dbt's own summary line. Output goes to a file and is printed only if
# the build fails.
build_marts() {
  local label=$1 started=$SECONDS log
  log=$(mktemp)
  if ! job build-marts --dbt-python "$DBT_PYTHON" >"$log" 2>&1; then
    cat "$log"
    echo "rehearsal: dbt build $label failed"
    exit 1
  fi
  grep -q "holding the grocery run lock" "$log" || { cat "$log"; echo "rehearsal: dbt build $label did not hold the run lock"; exit 1; }
  echo "rehearsal dbt build $label: $((SECONDS - started)) s, $(grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' "$log" | tail -n 1), under the run lock"
}

# The trigger the last run row recorded: the rehearsal's own name once
# the ETL has ops.pipeline_runs.trigger; before that, the job still hands
# it over and the row has no such column.
check_trigger() {
  local recorded
  recorded=$(job status | "$ETL_PYTHON" -c 'import json, sys; run = json.loads(sys.stdin.read().strip().splitlines()[-1])["last_run"]; print(run["trigger"] if "trigger" in run else "no column")')
  case "$recorded" in
    "$KS_RUN_TRIGGER") echo "rehearsal trigger: $recorded recorded on the run row" ;;
    "no column") echo "rehearsal trigger: not recorded, the pinned ETL has no ops.pipeline_runs.trigger column" ;;
    *) echo "rehearsal: the run row's trigger is '$recorded', expected '$KS_RUN_TRIGGER'"; exit 1 ;;
  esac
}

# mart_check <label> <mart|landing>: the same summary requests to the api
# and to api-landing, which must agree and must say where they read from.
# The optional third argument is how many seconds to keep trying while the
# api still answers from landing: it keeps a landing answer for a minute,
# so right after a build it can lag behind the marts.
mart_check() {
  "$ETL_PYTHON" "$(dirname "$0")/check_mart_matches_landing.py" \
    --mart-url "$API_BASE_URL" --landing-url "$LANDING_API_URL" \
    --through "$THROUGH" --expect-source "$2" --label "$1" --wait "${3:-0}"
}

figures() { "$ETL_PYTHON" "$(dirname "$0")/rehearsal_figures.py" "$@"; }

# Longer than the api's one-minute cache of landing answers.
CACHE_WAIT=90

echo "rehearsal step: migrate"
job migrate
job chain-check

plan=$(job plan --through "$THROUGH")
echo "rehearsal plan: $plan"
start=$(field "$plan" start)
end=$(field "$plan" end)
[ "$(field "$plan" days)" -gt 0 ] || { echo "rehearsal: nothing pending through $THROUGH; was the frozen window loaded?"; exit 1; }

# A fresh folder each run, as in the workflow.
out=$(mktemp -d)/sim-output
echo "rehearsal step: generate $start..$end"
job generate --start "$start" --end "$end" --output "$out"

# Stores that open on one of the rehearsal's dates: the sim's dimension
# file lists every store of the chain with its open date.
openings=$(figures openings --output "$out" --start "$start" --end "$end")
if [ -z "$openings" ]; then
  echo "rehearsal openings: none between $start and $end"
else
  echo "rehearsal openings: $openings"
fi
for id in $openings; do
  figures store --api-url "$API_BASE_URL" --portal-url "$PORTAL_URL" --store "$id" --expect absent \
    || { echo "rehearsal: store $id is visible before its opening"; exit 1; }
  echo "rehearsal opening before the load: store $id absent from /summary/stores, its summary and its portal page answer 404"
done
for url in "$API_BASE_URL" "$LANDING_API_URL"; do
  areas=$(figures trade-areas --api-url "$url") || { echo "rehearsal: $url: the trade areas count other stores than it lists ($areas)"; exit 1; }
  echo "rehearsal trade areas before the load: $areas"
done

echo "rehearsal step: load through $THROUGH"
job load --output "$out" --through "$THROUGH"
check_trigger
mart_check "after the load, before the build" landing
build_marts "after the load"
mart_check "after the load and the build" mart "$CACHE_WAIT"

echo "rehearsal counts before re-run: $(job counts)"
echo "rehearsal step: re-run $end"
job replace --output "$out" --start "$end" --end "$end"
echo "rehearsal counts after re-run: $(job counts)"
mart_check "after the re-run, before the build" landing
build_marts "after the re-run"
mart_check "after the re-run and the build" mart "$CACHE_WAIT"

echo "rehearsal plan after: $(job plan --through "$THROUGH")"
echo "rehearsal step: load again (nothing to do)"
job load --output "$out" --through "$THROUGH"

# The thresholds in force from 2026-01-01 were fitted so that clean
# store-days stay inside the bands; this counts any that do not.
echo "rehearsal clean-day flags: $(job clean-day-flags --output "$out" --start "$start" --end "$end")"

# A date loaded again with a different figure, before the marts are
# rebuilt: a mart built from the earlier load must not be served as
# current. The first rehearsal date is loaded again with its lowest-id
# store's sales raised by 1000; the dashboard must answer from the landing
# tables with the new total, then from the marts after a build, and after
# the original date is loaded and built again it must show the first
# total once more.
bump=1000.00
base=$(figures total --api-url "$API_BASE_URL")
expected=$(awk -v a="$base" -v b="$bump" 'BEGIN { printf "%.2f", a + b }')
changed=$(mktemp -d)/sim-output
cp -r "$out" "$changed"
figures bump --output "$changed" --date "$start" --amount "$bump" >/dev/null
echo "rehearsal step: load $start again with a store's sales raised by $bump"
job replace --output "$changed" --start "$start" --end "$start"
mart_check "after the late re-load, before the build" landing
figures require --api-url "$API_BASE_URL" --total "$expected" --source landing
echo "rehearsal late re-load before the build: dashboard total $base became $expected, from landing"
build_marts "after the late re-load"
figures require --api-url "$API_BASE_URL" --total "$expected" --source mart --wait "$CACHE_WAIT"
mart_check "after the late re-load and the build" mart "$CACHE_WAIT"
echo "rehearsal late re-load after the build: dashboard total $expected, from mart"
echo "rehearsal step: load $start again as the sim wrote it"
job replace --output "$out" --start "$start" --end "$start"
build_marts "after the original date is loaded again"
figures require --api-url "$API_BASE_URL" --total "$base" --source mart --wait "$CACHE_WAIT"
mart_check "after the original date is loaded again and the build" mart "$CACHE_WAIT"
echo "rehearsal late re-load undone: dashboard total $base, from mart"

echo "rehearsal step: wake the API, revalidate the portal and warm its pages, check both"
job warm --api-url "$API_BASE_URL"
warm_log=$(mktemp)
if ! job revalidate --portal-url "$PORTAL_URL" --api-url "$API_BASE_URL" --through "$THROUGH" >"$warm_log" 2>&1; then
  cat "$warm_log"
  echo "rehearsal: revalidation failed"
  exit 1
fi
cat "$warm_log"
echo "rehearsal warm list: $(sed -n 's/^revalidate: warming \([0-9][0-9]*\) pages.*/\1/p' "$warm_log") pages from the API's lists"
job verify --api-url "$API_BASE_URL" --portal-url "$PORTAL_URL" --through "$THROUGH"
for id in $openings; do
  grep -q "^page /stores/$id: database through $THROUGH " "$warm_log" \
    || { echo "rehearsal: the warm-up did not render store $id from the database"; exit 1; }
  figures store --api-url "$API_BASE_URL" --portal-url "$PORTAL_URL" --store "$id" --expect present --through "$THROUGH" \
    || { echo "rehearsal: store $id is missing after its opening"; exit 1; }
  echo "rehearsal opening after the load: store $id listed, warmed from the API's list, its summary 200 and its portal page from the database through $THROUGH"
done
for url in "$API_BASE_URL" "$LANDING_API_URL"; do
  areas=$(figures trade-areas --api-url "$url") || { echo "rehearsal: $url: the trade areas count other stores than it lists ($areas)"; exit 1; }
  echo "rehearsal trade areas after the load: $areas"
done
figures chain --api-url "$API_BASE_URL" --chain "$KS_CHAIN"
echo "rehearsal chain: $KS_CHAIN, checked against the database before the load and named on /health after it"
echo "rehearsal status: $(job status)"
# The rehearsal loads without the macro refresh, so this reads the run
# log and finds no refresh to judge; it proves the query runs.
macro=$(job macro-check)
echo "rehearsal macro check: $macro"
