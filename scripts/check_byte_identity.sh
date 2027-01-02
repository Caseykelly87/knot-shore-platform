#!/usr/bin/env bash
# Copies that one service keeps of another's files must stay identical,
# compared like with like.
#
# 1. Canonical files. The ETL commits the five canonical files of its
#    reference chain (CANONICAL_CHAIN_ID in src/grocery_load.py,
#    reference-8): its regression baseline. The API bundles the same five
#    files for the chain its contract names (tests/contracts/
#    etl_contract.json, fixtures.chain_id: knot-shore, the chain the live
#    site serves), built by the same ETL script with that chain's rules
#    file. The two folders hold different chains, so they are not
#    compared with each other. Without options this checks that each
#    folder holds exactly the five files. With --rebuild it generates
#    both chains' frozen window (2024-01-01 + 731 days, seeds 42 and 43)
#    and the later tree of the time-based holdout (seed 42 from
#    2025-12-02 for 729 days, scored on 2026-12-01 to 2027-11-30 with
#    the thresholds fitted through 2026-11-30) with the pinned sim,
#    builds each chain with the pinned ETL's
#    scripts/build_canonical_fixtures.py, and compares the result byte
#    for byte with the copy committed for that chain: reference-8 with
#    the ETL's files, the API's chain with the API's. That needs
#    SIM_PYTHON (an interpreter with the sim installed) and ETL_PYTHON
#    (one with the ETL's runtime pins) and takes about three to six
#    minutes on two cores.
#    The API's fixtures folder may also hold trade_area_profiles.csv, a
#    copy of the ETL's config/profiles/trade_area_profiles.csv that orders
#    trade areas in file mode; it must equal the ETL's file.
# 2. The portal generates its API types from a copy of the API's OpenAPI
#    document. Fail if the portal's copy differs from the API's file.
#
# Exit codes: 0 every check holds, 1 a copy differs or is missing, 2 bad
# usage.
set -euo pipefail
cd "$(dirname "$0")/.."

rebuild=0
case "${1:-}" in
  "") ;;
  --rebuild) rebuild=1 ;;
  *) echo "usage: $0 [--rebuild]" >&2; exit 2 ;;
esac

etl=services/etl/data/processed/canonical
api=services/api/app/fixtures
files="store_daily_metrics.parquet department_daily_metrics.parquet anomaly_flags.parquet dim_stores.parquet detection_quality.json"
# Copies of ETL files the API keeps beside its fixtures: name in the
# fixtures folder, then the ETL's file.
profiles_copy=trade_area_profiles.csv
profiles_source=services/etl/config/profiles/trade_area_profiles.csv
# The frozen window both copies were built from, and the seeds: training
# 42, holdout 43.
window_start=2024-01-01
window_days=731
# The time-based holdout: a later tree with the training seed, from a
# year before the scored window so the look-back rules have history,
# scored on the year after the last fit (the ETL's README).
later_start=2025-12-02
later_days=729
scored_start=2026-12-01
scored_end=2027-11-30
fitted_through=2026-11-30

etl_chain=$(sed -n 's/^CANONICAL_CHAIN_ID = "\([a-z0-9-]*\)".*/\1/p' services/etl/src/grocery_load.py)
# Git Bash on Windows usually has python but not python3.
PYTHON_BIN=${PYTHON_BIN:-$(command -v python3 || command -v python || true)}
if [ -z "$PYTHON_BIN" ]; then
  echo "MISSING    a Python interpreter (python3 or python) to read the API contract" >&2
  exit 1
fi
read -r api_chain api_rules < <("$PYTHON_BIN" -c '
import json, sys
fixtures = json.load(open(sys.argv[1], encoding="utf-8")).get("fixtures") or {}
print(fixtures.get("chain_id", ""), (fixtures.get("detection_rules") or {}).get("file", ""))
' services/api/tests/contracts/etl_contract.json | tr -d '\r')
if [ -z "$etl_chain" ] || [ -z "$api_chain" ]; then
  echo "MISSING    the ETL's CANONICAL_CHAIN_ID or the API contract's fixtures.chain_id" >&2
  exit 1
fi

if [ "$rebuild" = 1 ] && { [ -z "${SIM_PYTHON:-}" ] || [ -z "${ETL_PYTHON:-}" ]; }; then
  echo "--rebuild needs SIM_PYTHON (the sim installed) and ETL_PYTHON (the ETL's runtime pins)" >&2
  exit 2
fi

# JSON is text, so a Windows checkout may hold CRLF; hash it with CR
# stripped. Parquet is binary and hashed as is.
file_hash() {
  case "$1" in
    *.json|*.csv) sed 's/\r$//' "$1" | sha256sum ;;
    *) sha256sum < "$1" ;;
  esac | cut -d' ' -f1
}

status=0

# complete_set <label> <chain> <dir> [allowed copy]: the five files, and
# nothing else but the named copy.
complete_set() {
  local label=$1 chain=$2 dir=$3 allowed=${4:-} f path ok=1
  for f in $files; do
    if [ ! -f "$dir/$f" ]; then
      echo "MISSING    $chain $f ($dir)"
      ok=0
    fi
  done
  for path in "$dir"/*; do
    case " $files $allowed " in
      *" $(basename "$path") "*) ;;
      *) echo "UNEXPECTED $path"; ok=0 ;;
    esac
  done
  if [ "$ok" = 1 ]; then
    echo "OK         $label ($chain): the five files, nothing else${allowed:+ but $allowed}"
  else
    status=1
  fi
}

complete_set "ETL canonical files" "$etl_chain" "$etl"
complete_set "API fixtures" "$api_chain" "$api" "$profiles_copy"

if [ -f "$api/$profiles_copy" ]; then
  if [ ! -f "$profiles_source" ]; then
    echo "MISSING    $profiles_source (the API keeps a copy in $api)"
    status=1
  else
    a=$(file_hash "$api/$profiles_copy")
    b=$(file_hash "$profiles_source")
    if [ "$a" = "$b" ]; then
      echo "MATCH      $profiles_copy  $a"
    else
      echo "MISMATCH   $profiles_copy  api $a  etl $b"
      status=1
    fi
  fi
fi

# sim_tree <chain> <seed> <start> <days> <name>: init and backfill one
# tree into $work/<name> (init and backfill share the seed, because the
# promotion schedule depends on the init seed).
sim_tree() {
  local chain=$1 seed=$2 start=$3 days=$4 name=$5
  env -u KNOT_SHORE_DB_URL "$SIM_PYTHON" -m knot_shore init --chain "$chain" --seed "$seed" \
    --output "$work/$name" \
  && env -u KNOT_SHORE_DB_URL "$SIM_PYTHON" -m knot_shore backfill --chain "$chain" \
    --seed "$seed" --start-date "$start" --days "$days" --output "$work/$name"
}

# build <chain> <rules file or ""> <dir>: the three trees with the sim
# (seeds 42 and 43 over the frozen window, and the later seed-42 tree),
# then the canonical files with the ETL into <dir>.
build() {
  local chain=$1 rules=$2 out=$3 pids=() rules_args=()
  sim_tree "$chain" 42 "$window_start" "$window_days" "$chain-42" >"$work/$chain-42.log" 2>&1 &
  pids+=("$!")
  sim_tree "$chain" 43 "$window_start" "$window_days" "$chain-43" >"$work/$chain-43.log" 2>&1 &
  pids+=("$!")
  sim_tree "$chain" 42 "$later_start" "$later_days" "$chain-later" >"$work/$chain-later.log" 2>&1 &
  pids+=("$!")
  for pid in "${pids[@]}"; do
    wait "$pid" || { tail -n 20 "$work/$chain"-*.log; echo "FAILED     the sim run for $chain"; return 1; }
  done
  [ -z "$rules" ] || rules_args=(--rules-path "$rules")
  (
    cd services/etl && "$ETL_PYTHON" scripts/build_canonical_fixtures.py \
      --sim-output-root "$work/$chain-42" --output-dir "$out" "${rules_args[@]}" \
      --training-seed 42 --holdout-sim-output-root "$work/$chain-43" --holdout-seed 43 \
      --time-holdout-sim-output-root "$work/$chain-later" \
      --time-holdout-start "$scored_start" --time-holdout-end "$scored_end" \
      --fitted-through "$fitted_through"
  ) >"$work/$chain-build.log" 2>&1 || { tail -n 20 "$work/$chain-build.log"; echo "FAILED     the ETL build for $chain"; return 1; }
}

# compare_built <chain> <built dir> <committed dir> <whose copy>
compare_built() {
  local chain=$1 built=$2 committed=$3 whose=$4 f a b
  for f in $files; do
    [ -f "$committed/$f" ] || continue
    a=$(file_hash "$built/$f")
    b=$(file_hash "$committed/$f")
    if [ "$a" = "$b" ]; then
      echo "MATCH      $chain $f (rebuilt = $whose)  $a"
    else
      echo "MISMATCH   $chain $f  rebuilt $a  $whose $b"
      status=1
    fi
  done
}

if [ "$rebuild" = 1 ]; then
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  etl_rules=""
  [ ! -f "services/etl/config/chains/$etl_chain/detection_rules.yaml" ] \
    || etl_rules="config/chains/$etl_chain/detection_rules.yaml"
  if build "$etl_chain" "$etl_rules" "$work/out-$etl_chain"; then
    compare_built "$etl_chain" "$work/out-$etl_chain" "$etl" "ETL"
  else
    status=1
  fi
  if build "$api_chain" "$api_rules" "$work/out-$api_chain"; then
    compare_built "$api_chain" "$work/out-$api_chain" "$api" "API"
  else
    status=1
  fi
elif [ "$status" -eq 0 ]; then
  echo "The bytes of each set are compared with a fresh build of its own chain by --rebuild."
fi

openapi_api=services/api/openapi.json
openapi_portal=services/portal/openapi/economic-data-api.json
if [ ! -f "$openapi_api" ] || [ ! -f "$openapi_portal" ]; then
  echo "MISSING    $openapi_api or $openapi_portal"
  status=1
else
  a=$(file_hash "$openapi_api")
  b=$(file_hash "$openapi_portal")
  if [ "$a" = "$b" ]; then
    echo "MATCH      openapi.json  $a"
  else
    echo "MISMATCH   openapi.json  api $a  portal $b"
    status=1
  fi
fi

[ "$status" -eq 0 ] && echo "Every copy matches the file it copies."
exit "$status"
