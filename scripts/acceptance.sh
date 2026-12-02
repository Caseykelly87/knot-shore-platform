#!/usr/bin/env bash
# Acceptance test for the whole platform. Starts from empty volumes,
# builds and runs the stack, checks that the API serves the live ETL
# output, that the API and the portal return the canary values, that
# the detection report carries the seed-43 holdout, that the portal is not
# serving fixtures in place of the api and that the warehouse dbt build
# passed, then tears everything down. Prints PASS or the first failing check.
#
# Needs bash, curl and Docker Compose v2; runs under Git Bash on Windows.
# Set KEEP_UP=1 to leave the stack running after a pass.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

API=http://127.0.0.1:8000
PORTAL=http://127.0.0.1:3000

# Canary values, read from services/etl/data/processed/canonical at the
# pinned ETL commit. A fresh pipeline run must reproduce them.
SALES_2025=231189103.51
FLAGS=476
STORE_DAYS=5848
# The holdout block of detection_quality.json: the seed-43 tree scored
# with the thresholds fitted on seed 42.
HOLDOUT_SEED=43
HOLDOUT_INJECTED=313
HOLDOUT_CAUGHT=313
HOLDOUT_FALSE_POSITIVES=0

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

echo "1/6 Removing any earlier stack and its volumes"
docker compose down -v --remove-orphans >/dev/null 2>&1

echo "2/6 Building images, running both sim runs then etl, starting api (first build takes several minutes)"
docker compose up -d --build || fail "docker compose up: a build failed, sim-engine, sim-engine-holdout or etl exited non-zero, or the api never became healthy"

echo "3/6 Waiting for the portal healthcheck"
portal=$(docker compose ps -q portal)
for _ in $(seq 1 36); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] && break
  sleep 5
done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] || fail "portal not healthy after 3 minutes"

echo "4/6 Checking the API"
check "api /health mode" "$API/health" database grocery_pipeline mode
check "api 2025 net sales" "$API/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "api anomaly flags" "$API/anomalies?limit=1" "$FLAGS" total
check "api store-days" "$API/store-metrics?limit=1" "$STORE_DAYS" total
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

echo "5/6 Checking the portal"
check "portal /api/health mode" "$PORTAL/api/health" database grocery_pipeline mode
check "portal 2025 net sales" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "portal anomaly flags" "$PORTAL/api/anomalies?limit=1" "$FLAGS" total
check "portal store-days" "$PORTAL/api/store-metrics?limit=1" "$STORE_DAYS" total
not_fallback "portal /api/health" "$PORTAL/api/health"
not_fallback "portal /api/dashboard-summary" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31"
not_fallback "portal /api/anomalies" "$PORTAL/api/anomalies?limit=1"
not_fallback "portal /api/store-metrics" "$PORTAL/api/store-metrics?limit=1"
home=$(curl -fsS --max-time 60 "$PORTAL/") || fail "portal dashboard page / did not answer 200"
echo "  ok  portal / renders"
# A page prerendered from fixtures says "Demo Mode". In online mode the
# footer says "Live Data" even when the portal fell back to fixtures, so
# the footer cannot show a fallback; the header checks above do.
case $home in *"Demo Mode"*) fail "portal / says Demo Mode: it is serving fixtures, not the api" ;; esac
case $home in *"Live Data"*) ;; *) fail "portal / does not contain Live Data" ;; esac
echo "  ok  portal / says Live Data"

# Nothing waits for the warehouse service, so wait for it here. It
# starts when etl exits and usually finishes before the portal is up.
echo "6/6 Checking the warehouse dbt build"
warehouse=$(docker compose ps -a -q warehouse)
[ -n "$warehouse" ] || fail "warehouse: compose created no container (did etl exit 0?)"
for _ in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Status}}' "$warehouse" 2>/dev/null)" = exited ] && break
  sleep 5
done
state=$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$warehouse" 2>/dev/null)
case $state in
  "exited 0") ;;
  exited*) fail "warehouse: dbt build exited ${state#exited }: a model or a data test failed (see the warehouse-1 lines below)" ;;
  *) fail "warehouse: container state '${state% *}' after 5 minutes, not exited" ;;
esac
summary=$(docker compose logs --no-color warehouse | grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' | tail -n 1)
[ -n "$summary" ] || fail "warehouse: exited 0 but printed no dbt summary line"
echo "  ok  warehouse dbt build exited 0: $summary"

if [ "${KEEP_UP:-0}" = 1 ]; then
  echo "PASS (stack left running: $PORTAL)"
else
  docker compose down -v >/dev/null 2>&1
  echo "PASS"
fi
