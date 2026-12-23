#!/usr/bin/env bash
# Acceptance test for the whole platform. Starts from empty volumes,
# builds and runs the stack, then checks, in order:
#   - the copies one service keeps of another's files (the canonical
#     fixtures, the portal's copy of the API's OpenAPI document);
#   - the database: the frozen window in Postgres equals the canonical
#     files, the daily rehearsal loaded the expected rows, its re-run of
#     the last date changed no row count, and the thresholds in force for
#     the rehearsal's dates flag no margin on store-days the sim left
#     clean;
#   - the dbt marts: the first build (frozen window) exited 0, and before
#     the rehearsal started the marts gave the landing tables' figures
#     and the portal's committed snapshots equalled a fresh export from
#     the API; the rehearsal's two incremental builds exited 0, and
#     around each of them the API answered from the landing tables
#     before the build and from the marts after it, with equal figures;
#     and a date loaded again with a raised figure was served from the
#     landing tables with the new total until the next build, then from
#     the marts, and its original total came back when it was restored;
#   - the API: connected as the read-only role, database mode with the
#     rehearsal's data-through date, the canary values on the frozen
#     window, the seed-43 holdout block, /freshness, and every /summary
#     endpoint reporting served_from "mart", with the same figures as the
#     second API instance that can read only the landing tables;
#   - the portal: the same values through its proxy, no fixture
#     fallback, served_from "mart" on /api/health and on every summary
#     page, its revalidate route (401 without the token, 200 with it),
#     each page it lists to warm (the drilldowns included) built from the
#     database through the rehearsal's last date and then served from
#     cache, and the status of the other pages;
#   - the portal's live schema test (knot-shore mode): every summary
#     request in the portal's snapshot manifest, sent to this stack's
#     api, answers with exactly the fields of the portal's copy of the
#     OpenAPI document and passes the portal's runtime checks;
#   - signed-in triage (decision 0019), once the pinned ETL has the
#     triage schema and the pinned API its /triage routes: tokens signed
#     with a key pair made for this run; no token and an expired one are
#     refused; an analyst added to the main workspace (by the owner, as
#     an approved write would) acknowledges a flag, changes its status
#     with the version it read (and is refused with an older one), adds
#     a note and reads the audit trail; a second user starts a demo and
#     sees none of the main workspace's rows, through the API and in the
#     database as the API's role; the public /summary/exceptions answer
#     is the same before and after (apart from freshness.as_of, the time
#     of the answer) and sets no cookie; and the daily
#     job's purge-demos deletes the demo once it has expired (Clerk is
#     skipped: no secret key exists here). Before then it checks that
#     purge-demos finds no triage schema and does nothing;
#   - the marts' access and content: the read role reads every mart and
#     the landing-only role none, and a dbt build --full-refresh gives
#     the rows the incremental builds left, table by table.
# Then it tears everything down. Prints PASS or the first failing check.
#
# Two modes, chosen with --chain:
#   reference-8 (default)  the reference chain over the frozen window
#                          2024-01-01..2025-12-31, then the rehearsal over
#                          2026-01-01..03; every canary below is checked,
#                          and the frozen window's answers equal the
#                          snapshot manifest recorded for that chain.
#   knot-shore             the live chain over six weeks, 2026-03-01 to
#                          2026-04-11 (24 stores), then the rehearsal over
#                          2026-04-12..14, which crosses store 25's opening
#                          on 2026-04-13. Store 25 is not in the portal's
#                          build, so this proves a store that opens later:
#                          absent from /summary/stores and the portal before
#                          the load, listed, warmed and checked after it;
#                          the trade areas count only open stores, from the
#                          marts and the landing tables alike; /health
#                          names knot-shore. Its window holds no whole
#                          year, so the warehouse's published yearly totals
#                          are replaced (KS_DBT_VARS) and its canaries are
#                          its own.
#
# Needs bash, curl, openssl (for the triage test key) and Docker Compose
# v2; the knot-shore mode also needs
# Node 22 and pnpm for the portal's test (it installs the portal's
# packages with the lockfile). Runs under Git Bash on Windows.
# Set KEEP_UP=1 to leave the stack running after a pass.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
# page_cache_hit, the wait for a page to reach the portal's page cache.
. scripts/page_cache.sh

CHAIN=reference-8
case "${1:-}" in
  "") ;;
  --chain)
    CHAIN=${2:-}
    case $CHAIN in reference-8|knot-shore) ;; *) echo "usage: $0 [--chain reference-8|knot-shore]" >&2; exit 2 ;; esac
    ;;
  *) echo "usage: $0 [--chain reference-8|knot-shore]" >&2; exit 2 ;;
esac

# Git Bash rewrites arguments that look like Unix paths into Windows paths
# before a native program sees them, which breaks the container paths passed
# to docker below. This switches that off for docker only (curl still needs
# it for /dev/null); the variables do nothing outside Git Bash.
docker() { MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' command docker "$@"; }

API=http://127.0.0.1:8000
PORTAL=http://127.0.0.1:3000
# The portal's opt-in contract test, run against this stack's api. Its
# requests are the portal's snapshot manifest (knot-shore stores 1 to 24),
# so it runs in the knot-shore mode, whose stack lists stores 1 to 25.
LIVE_SCHEMA_TEST=tests/contract/live-api-schema.test.ts

# The holdout block of detection_quality.json: the seed-43 tree scored
# with the thresholds fitted on seed 42.
HOLDOUT_SEED=43
HOLDOUT_FALSE_POSITIVES=0
if [ "$CHAIN" = reference-8 ]; then
  # Canary values on the frozen window, read from
  # services/etl/data/processed/canonical at the pinned ETL commit (net
  # sales: the sum of the window's store rows). A fresh pipeline run must
  # reproduce them.
  WINDOW_START=2024-01-01
  WINDOW_DAYS=731
  WINDOW_END=2025-12-31
  WINDOW_SALES=456705957.38
  FLAGS=476
  STORE_DAYS=5848
  HOLDOUT_INJECTED=313
  HOLDOUT_CAUGHT=313
  # The daily rehearsal (compose service daily) loads 2026-01-01..03 on
  # top of the window. Row counts over the whole database afterwards, from
  # a run of scripts/rehearse_daily_job.sh against the pinned sim and ETL:
  # 8 stores x 3 days, 239 department rows (one store-day is missing a
  # department) and 3 flags, all on that store-day, under the thresholds
  # in force from 2026-01-01.
  DATA_THROUGH=2026-01-03
  DAILY_COUNTS="store=5872 department=58660 flags=479"
  STORES_AT_END=8
  # No store opens in the rehearsal's dates; store 9 does not exist.
  OPENING=""
  NOT_OPEN=9
  # The canonical files the ETL commits are this chain's, so the database
  # is compared with them as well as with this run's.
  CANONICAL_DIRS="/data/canonical /data/committed-canonical"
  DBT_VARS=""
else
  # The same steps over six weeks of knot-shore, from a run of the
  # stack's steps against the pinned sim, ETL, dbt and API: 24 stores x 42
  # days, then 24 + 25 + 25 store rows over the three rehearsal dates.
  WINDOW_START=2026-03-01
  WINDOW_DAYS=42
  WINDOW_END=2026-04-11
  WINDOW_SALES=82878080.57
  FLAGS=78
  STORE_DAYS=1008
  HOLDOUT_INJECTED=44
  HOLDOUT_CAUGHT=44
  DATA_THROUGH=2026-04-14
  DAILY_COUNTS="store=1082 department=10810 flags=85"
  STORES_AT_END=25
  OPENING=25
  # Store 26 opens on 2026-10-19.
  NOT_OPEN=26
  # The ETL commits only the reference chain's canonical files.
  CANONICAL_DIRS="/data/canonical"
  # The warehouse checks each listed year's net sales against the chain's
  # published totals; six weeks hold no whole year, so the knot-shore
  # totals are left out (reference-8's stay, and do not apply).
  DBT_VARS='{"expected_net_sales_by_chain": {"reference-8": {"2024": 225516853.87, "2025": 231189103.51}}}'
fi
# The settings compose.yml reads (see its header).
export KS_CHAIN=$CHAIN KS_WINDOW_START=$WINDOW_START KS_WINDOW_DAYS=$WINDOW_DAYS \
  KS_WINDOW_END=$WINDOW_END KS_REHEARSAL_THROUGH=$DATA_THROUGH KS_DBT_VARS=$DBT_VARS
# The local-only token compose.yml gives the portal and the rehearsal.
REVALIDATE_TOKEN=local-only-revalidate-secret
# compose.yml's stand-in for the API's read-only role, which the api
# service connects as, and its local-only password.
READ_ROLE=ks_reader
READ_PASSWORD=local-only-reader-password
# The role of the second API instance, which can read the landing tables
# and no mart (docker/postgres-init/01-read-role.sql).
LANDING_ROLE=ks_landing_reader
# Signed-in triage: the issuer and the portal origin compose.yml gives the
# api, the role its triage routes connect as and that role's local-only
# password, and the git-ignored folder for this run's key pair. The
# private key never leaves this machine and is made afresh on every run.
TRIAGE_ISSUER=https://clerk.knotshore.invalid
TRIAGE_PARTY=http://localhost:3000
APP_ROLE=ks_app
APP_PASSWORD=local-only-app-password
TRIAGE_KEY_DIR=.local/triage-test-key
TRIAGE_ANALYST=user_acceptance_analyst
TRIAGE_DEMO_USER=user_acceptance_demo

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

# sql_all <query>: every line the statement prints, from the stack's
# database.
sql_all() {
  docker compose exec -T postgres psql -U knotshore -d knotshore -tA -v ON_ERROR_STOP=1 -c "$1"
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

# make_triage_key: a fresh RSA key pair for this run's session tokens.
# The api reads the public half from KS_TRIAGE_JWT_KEY (compose.yml), as
# one line with literal \n, the form it also accepts from Cloud Run.
make_triage_key() {
  command -v openssl >/dev/null || fail "openssl is not on PATH; it makes the key the triage check signs its session tokens with"
  rm -rf "$TRIAGE_KEY_DIR"
  mkdir -p "$TRIAGE_KEY_DIR" || fail "could not create $TRIAGE_KEY_DIR"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$TRIAGE_KEY_DIR/private.pem" 2>/dev/null \
    || fail "openssl could not make the triage test key"
  openssl pkey -in "$TRIAGE_KEY_DIR/private.pem" -pubout -out "$TRIAGE_KEY_DIR/public.pem" 2>/dev/null \
    || fail "openssl could not write the triage test key's public half"
  KS_TRIAGE_JWT_KEY=$(awk '{printf "%s\\n", $0}' "$TRIAGE_KEY_DIR/public.pem" | tr -d '\r')
  export KS_TRIAGE_JWT_KEY
}

# mint <sub> [seconds valid] [azp]: a session token shaped like the sign-in
# service's (RS256, a key id, iss, sub, azp, iat, nbf, exp), signed in the
# api container with the API's own JWT library; the private key goes in
# on stdin and is not written there. A negative lifetime gives an expired
# token.
MINT_PY='
import sys, time
import jwt
sub, iss, azp, life = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
now = int(time.time())
claims = {"iss": iss, "sub": sub, "azp": azp, "sid": "sess_acceptance",
          "iat": now if life > 0 else now + life - 60, "nbf": now - 5 if life > 0 else now + life - 60,
          "exp": now + life}
print(jwt.encode(claims, sys.stdin.read(), algorithm="RS256", headers={"kid": "local-test-key"}))
'
mint() {
  docker compose exec -T api python -c "$MINT_PY" "$1" "$TRIAGE_ISSUER" "${3:-$TRIAGE_PARTY}" "${2:-600}" \
    < "$TRIAGE_KEY_DIR/private.pem" | tr -d '\r'
}

# triage <token|-> <method> <path> [json body]: one request to the api,
# printed as the body, a newline and the status. "-" sends no token.
triage() {
  local token=$1 method=$2 path=$3 body=${4:-}
  local args=(-sS --max-time 30 -X "$method" -w '\n%{http_code}')
  [ "$token" = - ] || args+=(-H "Authorization: Bearer $token")
  [ -z "$body" ] || args+=(-H "Content-Type: application/json" --data "$body")
  curl "${args[@]}" "$API$path"
}

# status_of / body_of: the two parts of triage's output.
status_of() { printf '%s' "${1##*$'\n'}"; }
body_of() { printf '%s' "${1%$'\n'*}"; }

# expect_status <label> <output> <status>
expect_status() {
  local got
  got=$(status_of "$2")
  [ "$got" = "$3" ] || fail "triage $1: status $got, expected $3 ($(body_of "$2" | head -c 300))"
}

# sql_as_app <user id> <query>: the last value the query prints, logged in
# as the triage role the way the api is and naming the user for one
# transaction, as the api does on every request.
sql_as_app() {
  docker compose exec -T -e PGPASSWORD="$APP_PASSWORD" postgres \
    psql -h 127.0.0.1 -U "$APP_ROLE" -d knotshore -tA -v ON_ERROR_STOP=1 \
    -c "BEGIN" -c "SELECT set_config('app.user_id', '$1', true)" -c "$2" -c "COMMIT" \
    | grep -v '^\(BEGIN\|COMMIT\)$' | tail -n 1
}

# public_exceptions <headers file>: the public /summary/exceptions answer
# without freshness.as_of (the time of the answer), its headers written
# to the file.
public_exceptions() {
  local body
  body=$(curl -fsS --max-time 30 -D "$1" "$API/summary/exceptions") || return 1
  printf '%s' "$body" | py 'import json, sys; b = json.load(sys.stdin); b.get("freshness", {}).pop("as_of", None); print(json.dumps(b, sort_keys=True))' | tr -d '\r'
}

# purge_demos: the daily job's purge-demos in the daily image, against the
# stack's database as the owner, with no Clerk secret key.
purge_demos() {
  docker compose run --rm --no-deps -T daily /opt/etl/bin/python /app/scripts/daily_job.py purge-demos 2>&1 | tr -d '\r'
}

check_triage() {
  local analyst demo expired out got main_ws flag total d store rule status version kind v2 by path demo_ws table tmp before after

  tmp=$(mktemp -d)
  before=$(public_exceptions "$tmp/before") || fail "api /summary/exceptions did not answer 200 before triage"

  out=$(triage - GET /triage/me)
  expect_status "without a token" "$out" 401
  echo "  ok  /triage/me without a token answers 401"
  expired=$(mint "$TRIAGE_ANALYST" -120) && [ -n "$expired" ] || fail "triage: could not sign a test token in the api container"
  out=$(triage "$expired" GET /triage/me)
  expect_status "with an expired token" "$out" 401
  out=$(triage "$(mint "$TRIAGE_ANALYST" 600 https://elsewhere.invalid)" GET /triage/me)
  expect_status "with a token minted for another origin" "$out" 401
  echo "  ok  an expired token and one minted for another origin answer 401"

  # The owner adds the analyst to the main workspace, as an approved write
  # to production would (docs/runbook.md, Signed-in triage).
  main_ws=$(sql "SELECT workspace_id FROM triage.workspaces WHERE kind = 'main'" | tr -d '\r')
  [ -n "$main_ws" ] || fail "triage: the migration made no main workspace"
  sql "INSERT INTO triage.members (workspace_id, user_id, role) VALUES ('$main_ws', '$TRIAGE_ANALYST', 'analyst')" >/dev/null \
    || fail "triage: the owner could not add the analyst to the main workspace"
  analyst=$(mint "$TRIAGE_ANALYST")

  out=$(triage "$analyst" GET /triage/me)
  expect_status "me as the analyst" "$out" 200
  got=$(body_of "$out" | py 'import json, sys; w = json.load(sys.stdin)["workspaces"]; print(" ".join(":".join((x["kind"], x["role"], x["workspace_id"])) for x in w))' | tr -d '\r')
  [ "$got" = "main:analyst:$main_ws" ] || fail "triage me as the analyst: workspaces '$got', expected the main workspace as analyst"
  echo "  ok  the analyst signs in with a locally signed token and sees the main workspace as analyst"

  out=$(triage "$analyst" GET "/triage/exceptions?limit=1")
  expect_status "the analyst's list" "$out" 200
  flag=$(body_of "$out" | py 'import json, sys; b = json.load(sys.stdin); i = b["items"][0]; print(b["total"], i["date"], i["store_id"], i["rule_id"], i["status"], i["version"], b["workspace"]["kind"])' | tr -d '\r') \
    || fail "triage: the analyst's list has no flag to triage"
  read -r total d store rule status version kind <<< "$flag"
  [ "$total" -gt 0 ] && [ "$status" = open ] && [ "$version" = 0 ] && [ "$kind" = main ] \
    || fail "triage: the newest flag reads '$flag', expected an untouched open flag (version 0) in the main workspace"
  echo "  ok  the analyst lists $total flags of marts.exception_list; the newest, $d store $store $rule, is open at version 0"
  path="/triage/exceptions/$d/$store/$rule"

  out=$(triage "$analyst" POST "$path/acknowledge")
  expect_status "acknowledge" "$out" 200
  got=$(body_of "$out" | py 'import json, sys; e = json.load(sys.stdin)["exception"]; print(e["acknowledged_by"], e["version"])' | tr -d '\r')
  read -r by version <<< "$got"
  [ "$by" = "$TRIAGE_ANALYST" ] && [ "$version" -ge 1 ] || fail "triage acknowledge: '$got', expected the analyst and a version of 1 or more"
  echo "  ok  acknowledged as $by (version $version)"

  out=$(triage "$analyst" PUT "$path/status" "{\"status\": \"investigating\", \"version\": $version}")
  expect_status "status change with the version read" "$out" 200
  got=$(body_of "$out" | py 'import json, sys; e = json.load(sys.stdin)["exception"]; print(e["status"], e["version"], e["updated_by"])' | tr -d '\r')
  read -r status v2 by <<< "$got"
  [ "$status" = investigating ] && [ "$v2" = $((version + 1)) ] && [ "$by" = "$TRIAGE_ANALYST" ] \
    || fail "triage status change: '$got', expected investigating at version $((version + 1)) by the analyst"
  echo "  ok  status set to investigating with version $version read (now version $v2)"
  out=$(triage "$analyst" PUT "$path/status" "{\"status\": \"resolved\", \"version\": $version}")
  expect_status "status change with an older version" "$out" 409
  got=$(body_of "$out" | py 'import json, sys; b = json.load(sys.stdin); print(b["code"], b["current"]["status"], b["current"]["version"])' | tr -d '\r')
  [ "$got" = "stale investigating $v2" ] || fail "triage stale change: '$got', expected 'stale investigating $v2'"
  echo "  ok  a change sent with the older version $version is refused as stale, with the state now (version $v2)"

  out=$(triage "$analyst" POST "$path/notes" '{"body": "Checked by the acceptance run."}')
  expect_status "add a note" "$out" 201
  got=$(body_of "$out" | py 'import json, sys; print(json.load(sys.stdin)["note"]["author_id"])' | tr -d '\r')
  [ "$got" = "$TRIAGE_ANALYST" ] || fail "triage note: author '$got', expected the analyst"
  echo "  ok  note added by the analyst"

  out=$(triage "$analyst" GET "$path")
  expect_status "the flag's detail" "$out" 200
  got=$(body_of "$out" | py '
import json, sys
b = json.load(sys.stdin)
actors = {a["actor_id"] for a in b["audit"]} | {n["author_id"] for n in b["notes"]}
print(" ".join(a["action"] for a in b["audit"]), "|", len(b["notes"]), "|", " ".join(sorted(actors)), "|", b["exception"]["status"])
' | tr -d '\r')
  [ "$got" = "created status_changed note_added | 1 | $TRIAGE_ANALYST | investigating" ] \
    || fail "triage audit trail: '$got', expected 'created status_changed note_added | 1 | $TRIAGE_ANALYST | investigating'"
  echo "  ok  the audit trail, written by the database: created, status_changed, note_added, all by the analyst"

  # A second user: no workspace until they start a demo, then a sandbox
  # that holds none of the main workspace's rows.
  demo=$(mint "$TRIAGE_DEMO_USER")
  out=$(triage "$demo" GET /triage/me)
  expect_status "me as the second user" "$out" 200
  got=$(body_of "$out" | py 'import json, sys; print(len(json.load(sys.stdin)["workspaces"]))' | tr -d '\r')
  [ "$got" = 0 ] || fail "triage: the second user belongs to $got workspace(s) before starting a demo"
  out=$(triage "$demo" GET /triage/exceptions)
  expect_status "the second user's list before a demo" "$out" 404
  out=$(triage "$demo" POST /triage/demo)
  expect_status "start a demo" "$out" 200
  demo_ws=$(body_of "$out" | py 'import json, sys; w = json.load(sys.stdin)["workspace"]; print(w["kind"], w["role"], w["workspace_id"])' | tr -d '\r')
  case $demo_ws in "demo analyst "*) ;; *) fail "triage demo: '$demo_ws', expected a demo workspace as analyst" ;; esac
  demo_ws=${demo_ws##* }
  [ "$demo_ws" != "$main_ws" ] || fail "triage demo: the demo is the main workspace"
  echo "  ok  the second user has no workspace, then starts a demo as its analyst"
  out=$(triage "$demo" GET "/triage/exceptions?limit=200")
  expect_status "the demo's list" "$out" 200
  got=$(body_of "$out" | py '
import json, sys
b = json.load(sys.stdin)
mine = sys.argv[1]
seen = [i for i in b["items"] if mine in (i["acknowledged_by"], i["updated_by"])]
print(b["workspace"]["workspace_id"], len(seen))
' "$TRIAGE_ANALYST" | tr -d '\r')
  [ "$got" = "$demo_ws 0" ] || fail "triage demo list: '$got', expected the demo workspace and no row the analyst wrote"
  out=$(triage "$demo" GET "$path")
  expect_status "the flag's detail in the demo" "$out" 200
  got=$(body_of "$out" | py '
import json, sys
b = json.load(sys.stdin)
mine = sys.argv[1]
print(sum(n["author_id"] == mine for n in b["notes"]) + sum(a["actor_id"] == mine for a in b["audit"]))
' "$TRIAGE_ANALYST" | tr -d '\r')
  [ "$got" = 0 ] || fail "triage demo: the flag's detail shows $got note(s) or audit row(s) of the main workspace"
  for table in exception_triage exception_notes audit_log members; do
    got=$(sql_as_app "$TRIAGE_DEMO_USER" "SELECT count(*) FROM triage.$table WHERE workspace_id = '$main_ws'" | tr -d '\r') \
      || fail "triage: could not read triage.$table as $APP_ROLE"
    [ "$got" = 0 ] || fail "triage: as $APP_ROLE for the demo user, row-level security shows $got row(s) of the main workspace in triage.$table"
  done
  got=$(sql_as_app "$TRIAGE_ANALYST" "SELECT count(*) FROM triage.exception_triage WHERE workspace_id = '$main_ws'" | tr -d '\r')
  [ "$got" = 1 ] || fail "triage: as $APP_ROLE for the analyst, the main workspace shows $got triage row(s), expected 1"
  echo "  ok  the demo shows none of the main workspace's rows, through the api and as $APP_ROLE in the database (the analyst's own row shows for the analyst)"
  out=$(triage "$analyst" POST /triage/demo)
  expect_status "a demo for a member of the main workspace" "$out" 409
  echo "  ok  a member of the main workspace cannot start a demo (409)"

  after=$(public_exceptions "$tmp/after") || fail "api /summary/exceptions did not answer 200 after triage"
  [ "$after" = "$before" ] || fail "api /summary/exceptions changed while triage wrote (apart from the time of the answer): the public answer must not show triage state"
  if grep -qi '^set-cookie:' "$tmp/before" "$tmp/after"; then
    fail "api /summary/exceptions sets a cookie"
  fi
  rm -rf "$tmp"
  echo "  ok  the public /summary/exceptions answer is the same before and after (apart from the time of the answer), and sets no cookie"

  # The daily job's purge: nothing before the demo expires, the demo and
  # its user after; Clerk is skipped because no secret key is set. The
  # count goes to standard output and the Clerk warning to standard error,
  # so the two lines come in either order.
  out=$(purge_demos) || { printf '%s\n' "$out"; fail "purge-demos failed before the demo expired"; }
  case $out in *"0 users left with no workspace"*) ;; *) printf '%s\n' "$out"; fail "purge-demos removed a demo that has not expired" ;; esac
  sql "UPDATE triage.workspaces SET expires_at = now() - interval '1 minute' WHERE workspace_id = '$demo_ws'" >/dev/null \
    || fail "triage: could not expire the demo"
  out=$(purge_demos) || { printf '%s\n' "$out"; fail "purge-demos failed after the demo expired"; }
  case $out in
    *"1 user left with no workspace"*"CLERK_SECRET_KEY is not set"*) ;;
    *"CLERK_SECRET_KEY is not set"*"1 user left with no workspace"*) ;;
    *) printf '%s\n' "$out"; fail "purge-demos: expected one user left with no workspace and Clerk skipped" ;;
  esac
  case $out in *"$TRIAGE_DEMO_USER"*) fail "purge-demos printed a user id" ;; esac
  got=$(sql "SELECT (SELECT count(*) FROM triage.workspaces WHERE kind = 'demo') || ' ' || (SELECT count(*) FROM triage.exception_triage WHERE workspace_id = '$main_ws') || ' ' || (SELECT count(*) FROM triage.members WHERE workspace_id = '$main_ws')" | tr -d '\r')
  [ "$got" = "0 1 1" ] || fail "purge-demos: demos, main triage rows and main members are '$got', expected '0 1 1'"
  out=$(triage "$demo" GET /triage/me)
  got=$(body_of "$out" | py 'import json, sys; print(len(json.load(sys.stdin)["workspaces"]))' | tr -d '\r')
  [ "$got" = 0 ] || fail "triage: the demo user still has $got workspace(s) after the purge"
  echo "  ok  purge-demos deletes the expired demo and names its one user (Clerk skipped, no key here); the main workspace is untouched"
}

echo "Acceptance for the $CHAIN chain: frozen window $WINDOW_START..$WINDOW_END, rehearsal through $DATA_THROUGH"
echo "1/8 Checking the copies the services keep of each other's files, and removing any earlier stack and its volumes"
if [ "$CHAIN" = knot-shore ]; then
  # Before the long build: the portal's test needs its packages.
  command -v pnpm >/dev/null || fail "pnpm is not on PATH; the knot-shore mode runs the portal's live schema test (Node 22, pnpm 9)"
  installed=$(pnpm --dir services/portal install --frozen-lockfile 2>&1) \
    || { printf '%s\n' "$installed" | tail -n 20; fail "pnpm install --frozen-lockfile failed in services/portal"; }
  echo "  ok  the portal's packages are installed for its live schema test"
fi
copies=$(bash scripts/check_byte_identity.sh 2>&1) || { printf '%s\n' "$copies"; fail "a service's copy of another's file is missing or differs (a canonical file set, or the portal's copy of the API's openapi.json; see above)"; }
echo "  ok  both canonical file sets are complete and the OpenAPI copy is identical (the bytes of each set are compared with a build of its chain in CI)"
docker compose down -v --remove-orphans >/dev/null 2>&1
make_triage_key
echo "  ok  a fresh key pair for this run's triage session tokens is in $TRIAGE_KEY_DIR (git-ignored)"

echo "2/8 Building images, starting postgres, running both sim runs, etl, the first dbt build, both api instances, the frozen-window checks, the portal and the daily rehearsal (first build takes several minutes)"
docker compose up -d --build || fail "docker compose up: a build failed, postgres never became healthy, sim-engine, sim-engine-holdout, etl, read-role-grants, warehouse, frozen-window-checks or daily exited non-zero, or an api or the portal never became healthy"

echo "3/8 Waiting for the portal healthcheck"
portal=$(docker compose ps -q portal)
for _ in $(seq 1 36); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] && break
  sleep 5
done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$portal" 2>/dev/null)" = healthy ] || fail "portal not healthy after 3 minutes"

echo "4/8 Checking the database"
state=$(wait_exited daily)
[ "$state" = "exited 0" ] || fail "daily: rehearsal state '$state', expected 'exited 0' (see the daily-1 lines below)"
# The ETL ships no command that compares the database with the canonical
# files, so the platform's copy of its test comparison runs in the daily
# image, against this run's files and the committed ones.
# shellcheck disable=SC2086 # CANONICAL_DIRS is a list of container paths
docker compose run --rm --no-deps -T daily /opt/etl/bin/python /app/scripts/check_db_matches_canonical.py $CANONICAL_DIRS \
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
trigger_line=$(printf '%s\n' "$daily_log" | sed -n 's/.*rehearsal trigger: //p' | tail -n 1 | tr -d '\r')
[ "$trigger_line" = "compose-rehearsal recorded on the run row" ] \
  || fail "daily: the rehearsal's trigger line is '$trigger_line', expected 'compose-rehearsal recorded on the run row' (the pinned ETL records ops.pipeline_runs.trigger)"
echo "  ok  trigger: $trigger_line"
# The chain: checked against the database before the load, named on
# /health after it. A store opening in the rehearsal's dates: absent
# before the load, listed and warmed after. The trade areas on both API
# instances count exactly the stores the API lists, before and after.
rehearsal_line() { printf '%s\n' "$daily_log" | tr -d '\r' | sed -n "s/.*rehearsal $1: //p" | tail -n 1; }
line=$(rehearsal_line chain)
[ "$line" = "$CHAIN, checked against the database before the load and named on /health after it" ] \
  || fail "daily: the rehearsal's chain line is '$line', expected $CHAIN"
echo "  ok  chain: $line"
line=$(rehearsal_line openings)
if [ -n "$OPENING" ]; then
  [ "$line" = "$OPENING" ] || fail "daily: the rehearsal saw openings '$line', expected store $OPENING"
  for when in before after; do
    line=$(rehearsal_line "opening $when the load")
    case $line in
      "store $OPENING "*) echo "  ok  opening $when the load: $line" ;;
      *) fail "daily: no 'rehearsal opening $when the load: store $OPENING' line (got '$line')" ;;
    esac
  done
  printf '%s\n' "$daily_log" | tr -d '\r' | grep -q "page /stores/$OPENING: database through $DATA_THROUGH (" \
    || fail "daily: the warm-up did not render /stores/$OPENING, which the API lists from its opening day"
  echo "  ok  the warm list taken from the API held /stores/$OPENING"
else
  case $line in "none between "*) echo "  ok  openings: $line" ;; *) fail "daily: unexpected openings line '$line'" ;; esac
fi
for when in before after; do
  lines=$(printf '%s\n' "$daily_log" | tr -d '\r' | sed -n "s/.*rehearsal trade areas $when the load: //p")
  [ "$(printf '%s\n' "$lines" | grep -c 'stores listed, trade areas count')" = 2 ] \
    || fail "daily: expected two 'rehearsal trade areas $when the load' lines (api and api-landing), got: $lines"
  echo "  ok  trade areas $when the load: $(printf '%s' "$lines" | tr '\n' ';')"
done
# The rehearsal's page count is compared with the API's lists below,
# once they are read.
warmed=$(rehearsal_line "warm list" | sed -n "s/^\([0-9][0-9]*\) pages from the API's lists\$/\1/p")
[ -n "$warmed" ] || fail "daily: no 'rehearsal warm list: <n> pages from the API's lists' line (got '$(rehearsal_line "warm list")')"
last_status=$(sql "SELECT status FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 1" | tr -d '\r') || fail "database: could not read ops.pipeline_runs"
[ "$last_status" = succeeded ] || fail "database: latest pipeline run is '$last_status', expected succeeded"
echo "  ok  latest pipeline run succeeded"

# The marts: one build over the frozen window, the checks that ran before
# the rehearsal, then the rehearsal's own builds and comparisons.
state=$(wait_exited warehouse)
[ "$state" = "exited 0" ] || fail "warehouse: the first dbt build state is '$state', expected 'exited 0': a model or a data test failed on Postgres (see the warehouse-1 lines below)"
summary=$(docker compose logs --no-color warehouse | grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' | tail -n 1 | tr -d '\r')
case $summary in *"ERROR=0"*) ;; *) fail "warehouse: no dbt summary with ERROR=0 in the log: '$summary'" ;; esac
echo "  ok  warehouse: first dbt build over the frozen window exited 0: $summary"
state=$(wait_exited frozen-window-checks)
[ "$state" = "exited 0" ] || fail "frozen-window-checks: state '$state', expected 'exited 0': a /summary answer from the marts differed from the landing tables, or the portal's committed snapshots differ from what the api serves (see the frozen-window-checks-1 lines below)"
gate=$(docker compose logs --no-color frozen-window-checks | tr -d '\r')
line=$(printf '%s\n' "$gate" | sed -n 's/.*mart check \[frozen window\]: //p' | tail -n 1)
case $line in
  "mart equals landing for "*" requests through $WINDOW_END") ;;
  *) fail "frozen-window-checks: no passing 'mart check [frozen window]' line through $WINDOW_END (got '$line')" ;;
esac
echo "  ok  frozen window, before the rehearsal: $line"
snapshots=$(printf '%s\n' "$gate" | sed -n 's/.*snapshot check: //p' | tail -n 1)
if [ "$CHAIN" = reference-8 ]; then
  case $snapshots in
    *"reference-8/manifest.json matches a fresh export (reference-8, $WINDOW_START..$WINDOW_END)") ;;
    *) fail "frozen-window-checks: the reference-8 snapshot manifest was not compared with the api (got '$snapshots')" ;;
  esac
else
  case $snapshots in
    "no manifest is recorded for knot-shore over $WINDOW_START..$WINDOW_END; not compared") ;;
    *) fail "frozen-window-checks: unexpected snapshot line for the short knot-shore window: '$snapshots'" ;;
  esac
fi
echo "  ok  snapshots: $snapshots"
# After each load and after each re-run, the api must have answered from
# the landing tables until the build, and from the marts after it. The
# late re-load is the case where a date already in the marts is loaded
# again with a different figure: the dashboard must show the new total
# from the landing tables until the marts are rebuilt, and from the marts
# (same total) after, and the original total again once the date is
# restored.
for pair in \
  "after the load, before the build|both paths answer from landing and agree for " \
  "after the load and the build|mart equals landing for " \
  "after the re-run, before the build|both paths answer from landing and agree for " \
  "after the re-run and the build|mart equals landing for " \
  "after the late re-load, before the build|both paths answer from landing and agree for " \
  "after the late re-load and the build|mart equals landing for " \
  "after the original date is loaded again and the build|mart equals landing for "; do
  label=${pair%%|*}
  want=${pair#*|}
  line=$(printf '%s\n' "$daily_log" | tr -d '\r' | sed -n "s/.*mart check \\[$label\\]: //p" | tail -n 1)
  case $line in
    "$want"*" requests through $DATA_THROUGH") echo "  ok  rehearsal, $label: $line" ;;
    *) fail "daily: no passing 'mart check [$label]' line through $DATA_THROUGH in its log (got '$line')" ;;
  esac
done
for want in \
  "late re-load before the build: dashboard total * became *, from landing" \
  "late re-load after the build: dashboard total *, from mart" \
  "late re-load undone: dashboard total *, from mart"; do
  line=$(printf '%s\n' "$daily_log" | tr -d '\r' | sed -n "s/.*rehearsal \(late re-load[^:]*:.*\)/\1/p" | grep -F -- "${want%%:*}:" | tail -n 1)
  # the expected lines carry * wildcards for the figures, so $want is a glob on purpose
  # shellcheck disable=SC2254
  case $line in
    $want) echo "  ok  rehearsal, $line" ;;
    *) fail "daily: no '$want' line in its log (got '$line'): the api did not notice a date loaded again with a new figure, or did not serve it from the marts after the build" ;;
  esac
done
for label in "after the load" "after the re-run" "after the late re-load" "after the original date is loaded again"; do
  line=$(printf '%s\n' "$daily_log" | tr -d '\r' | sed -n "s/.*rehearsal dbt build $label: //p" | tail -n 1)
  case $line in
    *" s, PASS="*"ERROR=0"*", under the run lock") echo "  ok  rehearsal: incremental dbt build $label took $line" ;;
    *) fail "daily: no passing 'rehearsal dbt build $label' line in its log (got '$line')" ;;
  esac
done

echo "5/8 Checking the API"
check "api /health mode" "$API/health" database grocery_pipeline mode
check "api /health data through" "$API/health" "$DATA_THROUGH" grocery_pipeline data_through
check "api /health chain" "$API/health" "$CHAIN" grocery_pipeline chain_id
check "api net sales $WINDOW_START..$WINDOW_END" "$API/dashboard-summary?start_date=$WINDOW_START&end_date=$WINDOW_END" "$WINDOW_SALES" total_sales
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
# The database has been built into marts and the rehearsal's last date has
# a build after it, so every summary must come from a mart.
for path in /summary/dashboard /summary/stores /summary/stores/1 /summary/departments /summary/departments/1 /summary/exceptions; do
  check "api $path source" "$API$path" database freshness source
  check "api $path served_from" "$API$path" mart served_from
done
check "api /health served_from" "$API/health" mart grocery_pipeline served_from
behind=$(curl -fsS --max-time 30 "$API/health" | py 'import json, sys; marts = json.load(sys.stdin)["grocery_pipeline"]["marts"]; print(" ".join(sorted(k for k, v in marts.items() if not (v["readable"] and v["current"]))))' | tr -d '\r') \
  || fail "api /health: no grocery_pipeline.marts in the answer"
[ -z "$behind" ] || fail "api /health: marts not readable and current: $behind (the read role lacks a grant, or the build did not reach them)"
echo "  ok  every mart is readable and current on /health"
# The run history on /health: the last runs newest first, the newest one
# the rehearsal's (its loads name the trigger compose-rehearsal), and the
# freshness target a boolean in database mode.
runs=$(curl -fsS --max-time 30 "$API/health" | py '
import json, sys
want = sys.argv[1]
g = json.load(sys.stdin)["grocery_pipeline"]
runs = g["recent_runs"]
target = g["on_target"]
ids = [r["run_id"] for r in runs]
newest = runs[0]["trigger"] if runs else None
problems = []
if not runs:
    problems.append("recent_runs is empty")
elif ids != sorted(ids, reverse=True):
    problems.append(f"recent_runs not newest first: {ids}")
elif newest != want:
    problems.append(f"the newest run ({ids[0]}) has trigger {newest!r}, expected {want}")
if not isinstance(target, bool):
    problems.append(f"on_target is {target!r}, not a boolean")
n = sum(r["trigger"] == want for r in runs)
if problems:
    print("; ".join(problems))
else:
    print(f"ok {len(runs)} runs newest first, {n} by {want}, on_target {str(target).lower()}")
' compose-rehearsal | tr -d '\r') || fail "api /health: no grocery_pipeline.recent_runs or on_target in the answer"
case $runs in
  ok\ *) echo "  ok  api /health recent_runs: ${runs#ok }" ;;
  *) fail "api /health: $runs" ;;
esac
# The same requests to the instance that cannot read the marts: the
# figures must be equal. The rehearsal did this after each build; this
# is the state the portal and the checks above saw.
out=$(docker compose run --rm --no-deps -T daily /opt/etl/bin/python /app/scripts/check_mart_matches_landing.py \
  --mart-url http://api:8000 --landing-url http://api-landing:8000 --through "$DATA_THROUGH" --label "end of the run" 2>&1) \
  || { printf '%s\n' "$out"; fail "the marts and the landing tables give different figures at the end of the run (see the FAIL lines above)"; }
echo "  ok  $(printf '%s\n' "$out" | tr -d '\r' | tail -n 1)"
# The api's pool keeps its connections open, so after the requests above
# its sessions show who it logs in as.
sessions=$(sql "SELECT count(*) FROM pg_stat_activity WHERE usename = '$READ_ROLE'" | tr -d '\r') || fail "database: could not read pg_stat_activity"
[ "${sessions:-0}" -gt 0 ] || fail "api: no database session as $READ_ROLE; compose.yml must give the api the read-only role's URL"
echo "  ok  the api reads the database as $READ_ROLE ($sessions session(s))"

echo "6/8 Checking the portal"
check "portal /api/health mode" "$PORTAL/api/health" database grocery_pipeline mode
check "portal /api/health served_from" "$PORTAL/api/health" mart grocery_pipeline served_from
check "portal net sales $WINDOW_START..$WINDOW_END" "$PORTAL/api/dashboard-summary?start_date=$WINDOW_START&end_date=$WINDOW_END" "$WINDOW_SALES" total_sales
check "portal anomaly flags through $WINDOW_END" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END" "$FLAGS" total
check "portal store-days through $WINDOW_END" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END" "$STORE_DAYS" total
not_fallback "portal /api/health" "$PORTAL/api/health"
not_fallback "portal /api/dashboard-summary" "$PORTAL/api/dashboard-summary?start_date=$WINDOW_START&end_date=$WINDOW_END"
not_fallback "portal /api/anomalies" "$PORTAL/api/anomalies?limit=1&end_date=$WINDOW_END"
not_fallback "portal /api/store-metrics" "$PORTAL/api/store-metrics?limit=1&end_date=$WINDOW_END"
# The revalidate route clears the cached data pages and renders nothing;
# the caller then requests each page on the warm list, which the daily
# job reads from the API at run time: the five index and insight pages,
# then every store in /summary/stores and every department in
# /summary/departments. The rehearsal has already done this once; doing
# it again must give the same result.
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
ids() { curl -fsS --max-time 30 "$API/summary/$1" | py 'import json, sys; print(" ".join(str(r[sys.argv[2]]) for r in json.load(sys.stdin)[sys.argv[1]]))' "$1" "$2" | tr -d '\r'; }
store_ids=$(ids stores store_id) || fail "api: /summary/stores did not answer"
department_ids=$(ids departments department_id) || fail "api: /summary/departments did not answer"
PAGES="/ /stores /departments /exceptions /about/detection-quality"
for id in $store_ids; do PAGES="$PAGES /stores/$id"; done
for id in $department_ids; do PAGES="$PAGES /departments/$id"; done
# shellcheck disable=SC2086 # word splitting on purpose
set -- $store_ids
[ "$#" = "$STORES_AT_END" ] || fail "api: /summary/stores lists $# stores, expected $STORES_AT_END through $DATA_THROUGH"
for want in /stores/1 /departments/1 ${OPENING:+/stores/$OPENING}; do
  printf '%s\n' $PAGES | grep -qx "$want" || fail "portal: the warm list from the API does not hold $want, so its freshness would not be checked"
done
pages=$(printf '%s\n' $PAGES | wc -l | tr -d ' ')
[ "$warmed" = "$pages" ] || fail "daily: the rehearsal warmed $warmed pages; the API's lists through $DATA_THROUGH give $pages"
echo "  ok  the API lists $STORES_AT_END stores: $pages pages to warm, the drilldowns included, as many as the rehearsal warmed"
for path in $PAGES; do
  html=$(curl -fsS --max-time 60 "$PORTAL$path") || fail "portal $path did not answer 200 after the revalidation"
  # The data-freshness line on most pages, the evaluation-window note on
  # /about/detection-quality: the first element with data-source.
  fresh=$(printf '%s' "$html" | grep -o '<[^>]*[[:space:]]data-source="[^"]*"[^>]*>' | head -n 1)
  [ -n "$fresh" ] || fail "portal $path: no element with data-source"
  case $fresh in *'data-source="database"'*) ;; *) fail "portal $path: freshness is not from the database: $fresh" ;; esac
  case $fresh in *"data-through=\"$DATA_THROUGH\""*) ;; *) fail "portal $path: freshness does not show data through $DATA_THROUGH: $fresh" ;; esac
  # Every page but the detection-quality page is built from a /summary
  # answer, and the portal puts the API's served_from on its freshness
  # element (never displayed).
  case $path in
    /about/*) ;;
    *) case $fresh in *'data-served-from="mart"'*) ;; *) fail "portal $path: freshness does not say the summary came from a mart: $fresh" ;; esac ;;
  esac
  # /exceptions reads its filters and page number from the URL, so Next
  # renders it on every request; the API answers it uses are cached under
  # the data tag instead. Check a filtered view from the database rather
  # than a page-cache hit.
  if [ "$path" = /exceptions ]; then
    html=$(curl -fsS --max-time 60 "$PORTAL/exceptions?severity=critical") || fail "portal /exceptions?severity=critical did not answer 200"
    fresh=$(printf '%s' "$html" | grep -o '<[^>]*[[:space:]]data-source="[^"]*"[^>]*>' | head -n 1)
    case $fresh in *'data-source="database"'*"data-through=\"$DATA_THROUGH\""*|*"data-through=\"$DATA_THROUGH\""*'data-source="database"'*) ;; *) fail "portal /exceptions?severity=critical: freshness is not from the database through $DATA_THROUGH: $fresh" ;; esac
    echo "  ok  portal $path built from the database through $DATA_THROUGH, rendered per request with its filters"
    continue
  fi
  # next start marks a page served from its cache with x-nextjs-cache:
  # HIT. The request above rendered the page; repeat requests reach the
  # cached copy once Next has written it (scripts/page_cache.sh).
  if seen=$(page_cache_hit "$PORTAL$path"); then
    case $seen in
      HIT) echo "  ok  portal $path built from the database through $DATA_THROUGH, then served from cache" ;;
      *) echo "  ok  portal $path built from the database through $DATA_THROUGH, then served from cache (x-nextjs-cache per request: $seen)" ;;
    esac
  else
    fail "portal $path: not served from the page cache on any of ${PAGE_CACHE_TRIES:-10} repeat requests ${PAGE_CACHE_PAUSE:-0.5} s apart (x-nextjs-cache per request: $seen; expected HIT)"
  fi
done
home=$(curl -fsS --max-time 60 "$PORTAL/") || fail "portal dashboard page / did not answer 200"
# The footer names the configured mode only; "Demo Mode" means the image
# was built or run offline.
case $home in *"Demo Mode"*) fail "portal / says Demo Mode: it was built or started in offline mode" ;; esac
case $home in *"Live Mode"*) ;; *) fail "portal / does not contain Live Mode" ;; esac
echo "  ok  portal / says Live Mode"
page /stores/99 404
page "/stores/$NOT_OPEN" 404
page /stores/1abc 404
page /departments 200
page /exceptions 200
page /about/detection-quality 200

if [ "$CHAIN" = knot-shore ]; then
  # A skipped test would pass silently, so the summary must show passes
  # and nothing skipped or failed.
  live=$(cd services/portal && LIVE_API_BASE_URL=$API pnpm exec vitest run "$LIVE_SCHEMA_TEST" 2>&1) \
    || { printf '%s\n' "$live" | tail -n 40; fail "portal live schema test: an api answer does not match the portal's OpenAPI copy or its runtime checks (see above)"; }
  tests=$(printf '%s\n' "$live" | tr -d '\r' | sed 's/\x1b\[[0-9;]*m//g' | grep -E '^[[:space:]]*Tests[[:space:]]' | tail -n 1)
  case $tests in
    *skipped*|*failed*|"") printf '%s\n' "$live" | tail -n 20; fail "portal live schema test: expected every test to run and pass, got '${tests:-no summary}'" ;;
    *passed*) echo "  ok  portal live schema test against the api: $(printf '%s' "$tests" | sed 's/^[[:space:]]*//')" ;;
    *) fail "portal live schema test: unexpected summary '$tests'" ;;
  esac
fi

echo "7/8 Checking signed-in triage"
openapi=$(curl -fsS --max-time 30 "$API/openapi.json") || fail "api /openapi.json did not answer 200"
if [ "$(sql "SELECT to_regnamespace('triage') IS NOT NULL" | tr -d '\r')" != t ]; then
  out=$(purge_demos) || { printf '%s\n' "$out"; fail "purge-demos failed on a database without the triage schema"; }
  case $out in *"no triage schema yet"*) ;; *) printf '%s\n' "$out"; fail "purge-demos: expected 'no triage schema yet'" ;; esac
  echo "  ok  the pinned ETL has no triage schema yet (its revision 0008), and purge-demos does nothing; triage not checked"
elif ! grep -q '"/triage/me"' <<< "$openapi"; then
  echo "  ok  the pinned API has no triage routes yet; triage not checked"
else
  check_triage
fi

# The first dbt build and its comparison with the landing tables were
# checked in step 4, before the rehearsal. What is left is the end state.
echo "8/8 Checking the marts' access and that the incremental builds equal a full refresh"
mart_end=$(sql "SELECT max(period_end) FROM marts.department_summary WHERE period_grain = 'window'" | tr -d '\r') \
  || fail "marts.department_summary is missing from the database"
[ "$mart_end" = "$DATA_THROUGH" ] || fail "marts.department_summary ends at '$mart_end', expected $DATA_THROUGH (the rehearsal's last build did not reach it)"
echo "  ok  marts.department_summary covers through $mart_end"
rows=$(sql_as_reader "SELECT count(*) FROM marts.department_summary" | tr -d '\r') \
  || fail "$READ_ROLE, logged in as the api logs in, cannot read marts.department_summary (dbt build without KS_READ_ROLE?)"
echo "  ok  $READ_ROLE reads marts.department_summary ($rows rows)"
mart_filter="table_schema = 'marts' AND table_type = 'BASE TABLE'"
mart_count=$(sql "SELECT count(*) FROM information_schema.tables WHERE $mart_filter" | tr -d '\r')
[ "${mart_count:-0}" -gt 0 ] || fail "database: no tables in the marts schema"
unreadable=$(sql "SELECT count(*) FROM information_schema.tables WHERE $mart_filter AND NOT has_table_privilege('$READ_ROLE', format('%I.%I', table_schema, table_name), 'SELECT')" | tr -d '\r')
[ "$unreadable" = 0 ] || fail "$READ_ROLE cannot select from $unreadable of the $mart_count mart tables (default privileges in docker/read-role-grants.sql, or KS_READ_ROLE on the build)"
echo "  ok  $READ_ROLE can select from all $mart_count mart tables"
open_marts=$(sql "SELECT count(*) FROM information_schema.tables WHERE $mart_filter AND has_table_privilege('$LANDING_ROLE', format('%I.%I', table_schema, table_name), 'SELECT')" | tr -d '\r')
schema_use=$(sql "SELECT has_schema_privilege('$LANDING_ROLE', 'marts', 'USAGE')" | tr -d '\r')
{ [ "$open_marts" = 0 ] && [ "$schema_use" = f ]; } || fail "$LANDING_ROLE can reach the marts (usage on the schema: $schema_use, $open_marts tables selectable); the landing comparison would read the marts too"
echo "  ok  $LANDING_ROLE can reach none of the marts, so api-landing answers from the landing tables"

# Incremental equals full refresh: copy every mart as the rehearsal left
# it, rebuild all of them from scratch, and compare table by table, in
# both directions and counting duplicates (EXCEPT ALL).
scratch=scratch_incremental
tables=$(sql_all "SELECT table_name FROM information_schema.tables WHERE $mart_filter ORDER BY 1" | tr -d '\r') || fail "database: could not list the marts"
sql "CREATE SCHEMA $scratch" >/dev/null || fail "database: could not create the scratch schema"
for t in $tables; do
  sql "CREATE TABLE $scratch.$t AS SELECT * FROM marts.$t" >/dev/null || fail "database: could not copy marts.$t"
done
full=$(docker compose run --rm --no-deps -T warehouse sh -c \
  'if [ -n "$KS_DBT_VARS" ]; then exec python run_dbt.py build --full-refresh --vars "$KS_DBT_VARS"; else exec python run_dbt.py build --full-refresh; fi' 2>&1) \
  || { printf '%s\n' "$full" | tail -n 40; fail "warehouse: dbt build --full-refresh failed on the rehearsed database (see the dbt output above)"; }
echo "  ok  dbt build --full-refresh: $(printf '%s\n' "$full" | grep -o 'PASS=[0-9][0-9]*.*TOTAL=[0-9][0-9]*' | tail -n 1 | tr -d '\r')"
for t in $tables; do
  # mart_builds is the builds' record, not a figure table: each build
  # stamps its own built_at. Compare what the API relies on, the load each
  # mart was built from; every other column of every other mart in full.
  cols='*'
  [ "$t" = mart_builds ] && cols='mart_name, source_load_id'
  differing=$(sql "SELECT count(*) FROM ((SELECT $cols FROM marts.$t EXCEPT ALL SELECT $cols FROM $scratch.$t) UNION ALL (SELECT $cols FROM $scratch.$t EXCEPT ALL SELECT $cols FROM marts.$t)) d" | tr -d '\r')
  [ "$differing" = 0 ] || fail "marts.$t: $differing rows differ between the incremental builds and --full-refresh (the incremental model drifted from its full definition)"
  count=$(sql "SELECT count(*) FROM marts.$t" | tr -d '\r')
  echo "  ok  marts.$t: incremental equals full refresh ($count rows)"
done
sql "DROP SCHEMA $scratch CASCADE" >/dev/null 2>&1 || fail "database: could not drop the scratch schema"

if [ "${KEEP_UP:-0}" = 1 ]; then
  echo "PASS (stack left running: $PORTAL)"
else
  docker compose down -v >/dev/null 2>&1
  echo "PASS"
fi
