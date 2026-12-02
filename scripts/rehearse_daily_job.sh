#!/usr/bin/env bash
# Rehearses the daily job inside the compose stack: the same steps the
# scheduled workflow runs (scripts/daily_job.py), for business dates
# after the frozen window instead of "yesterday", then a re-run of the
# last date. The compose daily service runs it after the ETL has loaded
# 2024-01-01 to 2025-12-31; scripts/acceptance.sh reads the lines that
# start with "rehearsal".
#
# Needs DATABASE_URL, SIM_PYTHON and ETL_DIR (set by docker/daily.Dockerfile)
# and the ETL's interpreter as ETL_PYTHON.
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
echo "rehearsal status: $(job status)"
