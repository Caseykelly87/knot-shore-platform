#!/usr/bin/env bash
# Acceptance test for the whole platform. Starts from empty volumes,
# builds and runs the stack, then checks, in order:
#   - the database: the frozen window in Postgres equals the canonical
#     files, the daily rehearsal loaded the expected rows, its re-run of
#     the last date changed no row count, and the thresholds in force for
#     the rehearsal's dates flag no margin on store-days the sim left
#     clean;
#   - the API: connected as the read-only role, database mode with the
#     rehearsal's data-through date, the canary values on the frozen
#     window, the seed-43 holdout block, /freshness and every /summary
#     endpoint;
#   - the portal: the same values through its proxy, no fixture
#     fallback, its revalidate route (401 without the token, 200 with
#     it), each page it lists to warm (the drilldowns included) built
#     from the database through the rehearsal's last date and then served
#     from cache, and the status of the other pages;
#   - the warehouse: dbt build on Postgres exited 0, built the marts over
#     the rehearsal's last date and granted them to the read role, which
#     the API's login can then read, and the API still answers
#     /summary/departments from the database.
# Then it tears everything down. Prints PASS or the first failing check.
#
# Needs bash, curl and Docker Compose v2; runs under Git Bash on Windows.
# Set KEEP_UP=1 to leave the stack running after a pass.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

# Git Bash rewrites arguments that look like Unix paths into Windows paths
# before a native program sees them, which breaks the container paths passed
# to docker below. This switches that off for docker only (curl still needs
# it for /dev/null); the variables do nothing outside Git Bash.
docker() { MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' command docker "$@"; }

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
# department) and 3 flags, all on that store-day, under the thresholds
# in force from 2026-01-01.
DATA_THROUGH=2026-01-03
DAILY_COUNTS="store=5872 department=58660 flags=479"
# The local-only token compose.yml gives the portal and the rehearsal.
REVALIDATE_TOKEN=local-only-revalidate-secret
# compose.yml's stand-in for the API's read-only role, which the api
# service connects as, and its local-only password.
READ_ROLE=ks_reader
READ_PASSWORD=local-only-reader-password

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

# sql <query>: the last value the statements print, from the stack's
# database.
sql() {
  docker compose exec -T postgres psql -U knotshore -d knotshore -tA -v ON_ERROR_STOP=1 -c "$1" | tail -n 1
}

# sql_as_reader <query>: as sql, but logged in as the read-only role with
# its password over TCP, the way the api connects.
sql_as_reader() {
  docker compose exec -T -e PGPASSWORD="$READ_PASSWORD" postgres \
    psql -h 127.0.0.1 -U "$READ_ROLE" -d knotshore -tA -v ON_ERROR_STOP=1 -c "$1" | tail -n 1
}

# py <code> [args]: run Python in the api container, JSON on stdin.
py() {
  docker compose exec -T api python -c "$@"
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

echo "2/7 Building images, starting postgres, running both sim runs, etl, the api, the portal and the daily rehearsal (first build takes several minutes)"
docker compose up -d --build || fail "docker compose up: a build failed, postgres never became healthy, sim-engine, sim-engine-holdout, etl, read-role-grants or daily exited non-zero, or the api or the portal never became healthy"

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
  || fail "database: the check did not pass; either the frozen window in Postgres differs from the canonical files (the etl's backfill and its parquet export disagree, or the load changed rows) or the checker could not run (container did not start, or the database was unreachable); read the output above"
daily_log=$(docker compose logs --no-color daily)
before=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal counts before re-run: //p' | tail -n 1 | tr -d '\r')
after=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal counts after re-run: //p' | tail -n 1 | tr -d '\r')
[ -n "$before" ] && [ -n "$after" ] || fail "daily: no 'rehearsal counts' lines in its log"
[ "$before" = "$DAILY_COUNTS" ] || fail "daily: rows after the incremental load are '$before', expected '$DAILY_COUNTS'"
echo "  ok  incremental load: $before"
[ "$after" = "$before" ] || fail "daily: re-running $DATA_THROUGH changed the row counts from '$before' to '$after' (a re-load must replace the date's rows)"
echo "  ok  re-run of $DATA_THROUGH changed no row count"
clean=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal clean-day flags: //p' | tail -n 1 | tr -d '\r')
[ -n "$clean" ] || fail "daily: no 'rehearsal clean-day flags' line in its log"
margin=$(printf '%s' "$clean" | py 'import json, sys; d = json.load(sys.stdin); print(d["flags_on_clean_days"].get("gross_margin_band", 0), d["clean_store_days"])') \
  || fail "daily: the clean-day line is not JSON: $clean"
[ "${margin% *}" = 0 ] || fail "daily: gross_margin_band flagged ${margin% *} of ${margin#* } store-days the sim left clean in 2026-01-01..$DATA_THROUGH (are the thresholds in force from 2026-01-01 loaded?)"
echo "  ok  no gross_margin_band flag on the ${margin#* } clean store-days of the rehearsal"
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
# The api's pool keeps its connections open, so after the requests above
# its sessions show who it logs in as.
sessions=$(sql "SELECT count(*) FROM pg_stat_activity WHERE usename = '$READ_ROLE'" | tr -d '\r') || fail "database: could not read pg_stat_activity"
[ "${sessions:-0}" -gt 0 ] || fail "api: no database session as $READ_ROLE; compose.yml must give the api the read-only role's URL"
echo "  ok  the api reads the database as $READ_ROLE ($sessions session(s))"

echo "6/7 Checking the portal"
check "portal /api/health mode" "$PORTAL/api/health" database grocery_pipeline mode
check "portal 2025 net sales" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31" "$SALES_2025" total_sales
check "portal anomaly flags through $WINDOW_END" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END" "$FLAGS" total
check "portal store-days through $WINDOW_END" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END" "$STORE_DAYS" total
not_fallback "portal /api/health" "$PORTAL/api/health"
not_fallback "portal /api/dashboard-summary" "$PORTAL/api/dashboard-summary?start_date=2025-01-01&end_date=2025-12-31"
not_fallback "portal /api/anomalies" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END"
not_fallback "portal /api/store-metrics" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END"
# The revalidate route clears the cached data pages and renders nothing;
# the caller then requests each page the pinned portal lists in
# PAGES_TO_WARM (lib/warm-pages.ts: the index pages and every drilldown;
# scripts/daily_job.py keeps a copy that the README guard holds equal).
# The rehearsal has already done this once; doing it again must give the
# same result.
code=$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' -X POST "$PORTAL/api/revalidate") || fail "portal revalidate: no response"
[ "$code" = 401 ] || fail "portal revalidate without a token: status $code, expected 401"
echo "  ok  portal revalidate without a token answers 401"
reval=$(curl -sS --max-time 60 -X POST -H "Authorization: Bearer $REVALIDATE_TOKEN" -w '\n%{http_code}' "$PORTAL/api/revalidate") || fail "portal revalidate: no response"
code=${reval##*$'\n'}
body=${reval%$'\n'*}
[ "$code" = 200 ] || fail "portal revalidate with the token: status $code ($body); 401 or 503: the token or the portal's REVALIDATE_SECRET; 409 or 502: the api is not serving its database, or a run is in progress"
got=$(printf '%s' "$body" | field revalidated) || fail "portal revalidate: no 'revalidated' in its answer"
[ "$got" = True ] || fail "portal revalidate: revalidated is $got"
got=$(printf '%s' "$body" | field data_through) || fail "portal revalidate: no data_through in its answer"
[ "$got" = "$DATA_THROUGH" ] || fail "portal revalidate: data_through $got, expected $DATA_THROUGH"
echo "  ok  portal revalidate with the token answers 200, data through $got"
PAGES=$(sed -n '/PAGES_TO_WARM/,/]/p' services/portal/lib/warm-pages.ts | grep -o '"/[^"]*"' | tr -d '"')
[ -n "$PAGES" ] || fail "portal: no PAGES_TO_WARM list in services/portal/lib/warm-pages.ts"
# The drilldowns are prerendered too, so each one must show the database
# and the rehearsal's date like the index pages, not only answer 200.
for want in /stores/1 /departments/1; do
  printf '%s\n' $PAGES | grep -qx "$want" || fail "portal: PAGES_TO_WARM does not list $want, so its freshness would not be checked"
done
echo "  ok  portal lists $(printf '%s\n' $PAGES | wc -l | tr -d ' ') pages to warm, the drilldowns included"
for path in $PAGES; do
  html=$(curl -fsS --max-time 60 "$PORTAL$path") || fail "portal $path did not answer 200 after the revalidation"
  # The data-freshness line on most pages, the evaluation-window note on
  # /about/detection-quality: the first element with data-source.
  fresh=$(printf '%s' "$html" | grep -o '<[^>]*[[:space:]]data-source="[^"]*"[^>]*>' | head -n 1)
  [ -n "$fresh" ] || fail "portal $path: no element with data-source"
  case $fresh in *'data-source="database"'*) ;; *) fail "portal $path: freshness is not from the database: $fresh" ;; esac
  case $fresh in *"data-through=\"$DATA_THROUGH\""*) ;; *) fail "portal $path: freshness does not show data through $DATA_THROUGH: $fresh" ;; esac
  # next start marks a page served from its cache with x-nextjs-cache:
  # HIT. Right after a revalidation Next can render a page twice, so up to
  # three repeat requests may reach the cached copy.
  for _ in 1 2 3; do
    cache=$(curl -fsS --max-time 60 -D - -o /dev/null "$PORTAL$path" | tr -d '\r' | sed -n 's/^x-nextjs-cache:[[:space:]]*//Ip' | head -n 1)
    [ "$cache" = HIT ] && break
  done
  [ "$cache" = HIT ] || fail "portal $path: three repeat requests were not served from the page cache (x-nextjs-cache '$cache', expected HIT)"
  echo "  ok  portal $path built from the database through $DATA_THROUGH, then served from cache"
done
home=$(curl -fsS --max-time 60 "$PORTAL/") || fail "portal dashboard page / did not answer 200"
# The footer names the configured mode only; "Demo Mode" means the image
# was built or run offline.
case $home in *"Demo Mode"*) fail "portal / says Demo Mode: it was built or started in offline mode" ;; esac
case $home in *"Live Mode"*) ;; *) fail "portal / does not contain Live Mode" ;; esac
echo "  ok  portal / says Live Mode"
page /stores/99 404
page /stores/1abc 404
page /departments 200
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
rows=$(sql_as_reader "SELECT count(*) FROM marts.department_summary" | tr -d '\r') \
  || fail "warehouse: $READ_ROLE, logged in as the api logs in, cannot read marts.department_summary (dbt build without KS_READ_ROLE?)"
echo "  ok  $READ_ROLE reads marts.department_summary ($rows rows)"
# The api reads the mart when it is current and computes the same figures
# from the landing tables when it is not or cannot be read; its answer
# does not say which. So this checks what can be seen: the read role can
# read the mart (above) and the summary is still served from the
# database after the build. The api caches the summary per data state,
# which the build does not change, so this answer may come from the
# cache.
check "api /summary/departments source after the warehouse build" "$API/summary/departments" database freshness source

if [ "${KEEP_UP:-0}" = 1 ]; then
  echo "PASS (stack left running: $PORTAL)"
else
  docker compose down -v >/dev/null 2>&1
  echo "PASS"
fi
