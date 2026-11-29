#!/usr/bin/env bash
# Acceptance test for the whole platform. Starts from empty volumes,
# builds and runs the stack, checks that the API serves the live ETL
# output and that the API and the portal return the canary values, then
# tears everything down. Prints PASS or the first failing check.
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

echo "1/5 Removing any earlier stack and its volumes"
docker compose down -v --remove-orphans >/dev/null 2>&1

echo "2/5 Building images, running sim-engine then etl, starting api (first build takes several minutes)"
docker compose up -d --build || fail "docker compose up: a build failed, sim-engine or etl exited non-zero, or the api never became healthy"

echo "3/5 Waiting for the portal healthcheck"
portal=$(docker compose ps -q portal)
for _ in $(seq 1 36); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] && break
  sleep 5
done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] || fail "portal not healthy after 3 minutes"

echo "4/5 Checking the API"
check "api /health mode" "$API/health" live grocery_pipeline mode
check "api 2025 net sales" "$API/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "api anomaly flags" "$API/anomalies?limit=1" "$FLAGS" total
check "api store-days" "$API/store-metrics?limit=1" "$STORE_DAYS" total

echo "5/5 Checking the portal"
check "portal /api/health mode" "$PORTAL/api/health" live grocery_pipeline mode
check "portal 2025 net sales" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "portal anomaly flags" "$PORTAL/api/anomalies?limit=1" "$FLAGS" total
check "portal store-days" "$PORTAL/api/store-metrics?limit=1" "$STORE_DAYS" total
home=$(curl -fsS --max-time 60 "$PORTAL/") || fail "portal dashboard page / did not answer 200"
echo "  ok  portal / renders"
# The footer names the data source. A page prerendered from fixtures says
# "Demo Mode"; a page that fell back to fixtures says "Live Data (Fallback)".
case $home in *"Demo Mode"*) fail "portal / says Demo Mode: it is serving fixtures, not the api" ;; esac
case $home in *"Fallback"*) fail "portal / says Fallback: it could not reach the api and served fixtures" ;; esac
case $home in *"Live Data"*) ;; *) fail "portal / does not contain Live Data" ;; esac
echo "  ok  portal / says Live Data"

if [ "${KEEP_UP:-0}" = 1 ]; then
  echo "PASS (stack left running: $PORTAL)"
else
  docker compose down -v >/dev/null 2>&1
  echo "PASS"
fi
