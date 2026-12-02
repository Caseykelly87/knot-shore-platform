#!/usr/bin/env bash
# Acceptance test for the whole platform. Starts from empty volumes,
# builds and runs the stack, then checks, in order:
#   - the database: the frozen window in Postgres equals the canonical
#     files, the daily rehearsal loaded the expected rows and its re-run
#     of the last date changed no row count;
#   - the API: database mode with the rehearsal's data-through date, the
#     canary values on the frozen window, the seed-43 holdout block,
#     /freshness and every /summary endpoint;
#   - the portal: the same values through its proxy, no fixture
#     fallback, and the status of each page;
#   - the warehouse: dbt build on Postgres exited 0 and built the marts
#     over the rehearsal's last date.
# Then it tears everything down. Prints PASS or the first failing check.
#
# Needs bash, curl and Docker Compose v2; runs under Git Bash on Windows.
# Set KEEP_UP=1 to leave the stack running after a pass.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

API=http://127.0.0.1:8000
PORTAL=http://127.0.0.1:3000

# Canary values on the frozen window, read from
# services/etl/data/processed/canonical at the pinned ETL commit. A fresh
# pipeline run must reproduce them.
WINDOW_END=2025-12-31
SALES_2025=231189103.51
FLAGS=476
STORE_DAYS=5848
# The holdout block of detection_quality.json: the seed-43 tree scored
# with the thresholds fitted on seed 42.
HOLDOUT_SEED=43
HOLDOUT_INJECTED=313
HOLDOUT_CAUGHT=313
HOLDOUT_FALSE_POSITIVES=0
# The daily rehearsal (compose service daily) loads 2026-01-01..03 on
# top of the window. Row counts over the whole database afterwards, from
# a run of scripts/rehearse_daily_job.sh against the pinned sim and ETL:
# 8 stores x 3 days, 239 department rows (one store-day is missing a
# department) and 29 flags.
DATA_THROUGH=2026-01-03
DAILY_COUNTS="store=5872 department=58660 flags=505"

fail() {
  echo "FAIL: $1"
  docker compose ps -a
  docker compose logs --no-color --tail 30
  docker compose down -v >/dev/null 2>&1
  exit 1
}

# Ctrl-C or a termination signal tears the stack down. Normal exits and
# fail() already do it, so there is no EXIT trap and nothing runs twice.
on_signal() {
  echo
  echo "Interrupted: removing the stack and its volumes"
  docker compose down -v >/dev/null 2>&1
  exit 130
}
trap on_signal INT TERM

# Print one field of the JSON on stdin. Python runs inside the api
# container, so the host needs no jq.
field() {
  docker compose exec -T api python -c \
    'import functools, json, sys; print(functools.reduce(lambda d, k: d[k], sys.argv[1:], json.load(sys.stdin)))' "$@"
}

# check <label> <url> <expected> <json keys...>
check() {
  local label=$1 url=$2 want=$3 body got
  shift 3
  body=$(curl -fsS --max-time 30 "$url") || fail "$label: $url did not answer 200"
  got=$(printf '%s' "$body" | field "$@") || fail "$label: field $* missing from $url"
  [ "$got" = "$want" ] || fail "$label: got $got, expected $want"
  echo "  ok  $label = $got"
}

# not_fallback <label> <url>: the portal sets "X-Data-Source: fallback" on a
# response that is the bundled fixture because the api was unreachable. The
# fixtures hold the same numbers as the canonical files, so the value checks
# cannot tell the two apart; this header can. Header names are matched
# case-insensitively, and no header means the response came from the api.
not_fallback() {
  local label=$1 url=$2 headers
  headers=$(curl -fsS --max-time 30 -D - -o /dev/null "$url") || fail "$label: $url did not answer 200"
  if printf '%s' "$headers" | tr -d '\r' | grep -qi '^x-data-source:[[:space:]]*fallback[[:space:]]*$'; then
    fail "$label: $url carries X-Data-Source: fallback, so the portal served fixtures because it could not reach the api"
  fi
  echo "  ok  $label is not a fixture fallback"
}

# page <path> <expected status>: one portal page, by HTTP status only.
page() {
  local path=$1 want=$2 got
  got=$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' "$PORTAL$path") || fail "portal page $path: no response"
  [ "$got" = "$want" ] || fail "portal page $path: status $got, expected $want"
  echo "  ok  portal page $path answers $got"
}

# sql <query>: one value from the stack's database.
sql() {
  docker compose exec -T postgres psql -U knotshore -d knotshore -tAc "$1"
}

# wait_exited <service>: wait up to 5 minutes for a one-shot service and
# print "exited <code>", or its state if it never exits.
wait_exited() {
  local id
  id=$(docker compose ps -a -q "$1")
  [ -n "$id" ] || { echo "missing"; return; }
  for _ in $(seq 1 60); do
    [ "$(docker inspect -f '{{.State.Status}}' "$id" 2>/dev/null)" = exited ] && break
    sleep 5
  done
  docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$id" 2>/dev/null
}

echo "1/7 Removing any earlier stack and its volumes"
docker compose down -v --remove-orphans >/dev/null 2>&1

echo "2/7 Building images, starting postgres, running both sim runs, etl, the api and the daily rehearsal (first build takes several minutes)"
docker compose up -d --build || fail "docker compose up: a build failed, postgres never became healthy, sim-engine, sim-engine-holdout, etl or daily exited non-zero, or the api never became healthy"

echo "3/7 Waiting for the portal healthcheck"
portal=$(docker compose ps -q portal)
for _ in $(seq 1 36); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] && break
  sleep 5
done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] || fail "portal not healthy after 3 minutes"

echo "4/7 Checking the database"
state=$(wait_exited daily)
[ "$state" = "exited 0" ] || fail "daily: rehearsal state '$state', expected 'exited 0' (see the daily-1 lines below)"
# The ETL ships no command that compares the database with the canonical
# files, so the platform's copy of its test comparison runs in the daily
# image, against this run's files and the committed ones.
docker compose run --rm --no-deps -T daily /opt/etl/bin/python /app/scripts/check_db_matches_canonical.py /data/canonical /data/committed-canonical \
  || fail "database: the frozen window in Postgres differs from the canonical files (the etl's backfill and its parquet export disagree, or the load changed rows)"
daily_log=$(docker compose logs --no-color daily)
before=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal counts before re-run: //p' | tail -n 1 | tr -d '\r')
after=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal counts after re-run: //p' | tail -n 1 | tr -d '\r')
[ -n "$before" ] && [ -n "$after" ] || fail "daily: no 'rehearsal counts' lines in its log"
[ "$before" = "$DAILY_COUNTS" ] || fail "daily: rows after the incremental load are '$before', expected '$DAILY_COUNTS'"
echo "  ok  incremental load: $before"
[ "$after" = "$before" ] || fail "daily: re-running $DATA_THROUGH changed the row counts from '$before' to '$after' (a re-load must replace the date's rows)"
echo "  ok  re-run of $DATA_THROUGH changed no row count"
last_status=$(sql "SELECT status FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 1" | tr -d '\r') || fail "database: could not read ops.pipeline_runs"
[ "$last_status" = succeeded ] || fail "database: latest pipeline run is '$last_status', expected succeeded"
echo "  ok  latest pipeline run succeeded"

echo "5/7 Checking the API"
check "api /health mode" "$API/health" database grocery_pipeline mode
check "api /health data through" "$API/health" "$DATA_THROUGH" grocery_pipeline data_through
check "api 2025 net sales" "$API/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "api anomaly flags through $WINDOW_END" "$API/anomalies?limit=1&end_date=$WINDOW_END" "$FLAGS" total
check "api store-days through $WINDOW_END" "$API/store-metrics?limit=1&end_date=$WINDOW_END" "$STORE_DAYS" total
# The api serves holdout as null when the report has none, which happens
# when the etl ran without the seed-43 tree.
DQ="$API/insights/detection-quality"
body=$(curl -fsS --max-time 30 "$DQ") || fail "api holdout: $DQ did not answer 200"
holdout=$(printf '%s' "$body" | field holdout) || fail "api holdout: $DQ has no holdout field (api pin older than the holdout fields?)"
[ "$holdout" != None ] || fail "api holdout: $DQ has holdout null: the etl ran without the seed-43 tree (check sim-engine-holdout and the etl command)"
echo "  ok  api holdout block present"
check "api holdout seed" "$DQ" "$HOLDOUT_SEED" holdout seed
check "api holdout injected store-days" "$DQ" "$HOLDOUT_INJECTED" holdout global injected_pairs
check "api holdout store-days caught" "$DQ" "$HOLDOUT_CAUGHT" holdout global matched_pairs
check "api holdout false positives" "$DQ" "$HOLDOUT_FALSE_POSITIVES" holdout false_positives
check "api /freshness source" "$API/freshness" database source
check "api /freshness data through" "$API/freshness" "$DATA_THROUGH" data_through
check "api /freshness last run" "$API/freshness" succeeded last_run status
for path in /summary/dashboard /summary/stores /summary/stores/1 /summary/departments /summary/departments/1 /summary/exceptions; do
  check "api $path source" "$API$path" database freshness source
done

echo "6/7 Checking the portal"
check "portal /api/health mode" "$PORTAL/api/health" database grocery_pipeline mode
check "portal 2025 net sales" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "portal anomaly flags through $WINDOW_END" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END" "$FLAGS" total
check "portal store-days through $WINDOW_END" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END" "$STORE_DAYS" total
not_fallback "portal /api/health" "$PORTAL/api/health"
not_fallback "portal /api/dashboard-summary" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31"
not_fallback "portal /api/anomalies" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END"
not_fallback "portal /api/store-metrics" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END"
home=$(curl -fsS --max-time 60 "$PORTAL/") || fail "portal dashboard page / did not answer 200"
echo "  ok  portal / renders"
# A page prerendered from fixtures says "Demo Mode". In online mode the
# footer says "Live Data" even when the portal fell back to fixtures, so
# the footer cannot show a fallback; the header checks above do.
case $home in *"Demo Mode"*) fail "portal / says Demo Mode: it is serving fixtures, not the api" ;; esac
case $home in *"Live Data"*) ;; *) fail "portal / does not contain Live Data" ;; esac
echo "  ok  portal / says Live Data"
page /stores/1 200
page /stores/99 404
page /stores/1abc 404
page /departments 200
page /departments/1 200
page /exceptions 200
page /about/detection-quality 200

# Nothing waits for the warehouse service, so wait for it here. It
# starts when the daily rehearsal exits and usually finishes before the
# portal is up.
echo "7/7 Checking the warehouse dbt build on Postgres"
state=$(wait_exited warehouse)
case $state in
  "exited 0") ;;
  missing) fail "warehouse: compose created no container (did daily exit 0?)" ;;
  exited*) fail "warehouse: dbt build exited ${state#exited }: a model or a data test failed on Postgres (see the warehouse-1 lines below)" ;;
  *) fail "warehouse: container state '${state% *}' after 5 minutes, not exited" ;;
esac
summary=$(docker compose logs --no-color warehouse | grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' | tail -n 1)
[ -n "$summary" ] || fail "warehouse: exited 0 but printed no dbt summary line"
echo "  ok  warehouse dbt build exited 0: $summary"
mart_end=$(sql "SELECT max(period_end) FROM marts.department_summary WHERE period_grain = 'window'" | tr -d '\r') \
  || fail "warehouse: marts.department_summary is missing from the database"
[ "$mart_end" = "$DATA_THROUGH" ] || fail "warehouse: marts.department_summary ends at '$mart_end', expected $DATA_THROUGH (dbt ran before the daily rehearsal finished?)"
echo "  ok  marts.department_summary covers through $mart_end"

if [ "${KEEP_UP:-0}" = 1 ]; then
  echo "PASS (stack left running: $PORTAL)"
else
  docker compose down -v >/dev/null 2>&1
  echo "PASS"
fi
