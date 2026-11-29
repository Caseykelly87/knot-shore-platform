#!/usr/bin/env bash
# The API bundles copies of the ETL's five canonical files as its offline
# fixtures. Fail if a copy differs from the ETL's file, if one is missing,
# or if either folder holds a file outside the set.
set -euo pipefail
cd "$(dirname "$0")/.."

etl=services/etl/data/processed/canonical
api=services/api/app/fixtures
files="store_daily_metrics.parquet department_daily_metrics.parquet anomaly_flags.parquet dim_stores.parquet detection_quality.json"

# JSON is text, so a Windows checkout may hold CRLF; hash it with CR
# stripped. Parquet is binary and hashed as is.
file_hash() {
  case "$1" in
    *.json) sed 's/\r$//' "$1" | sha256sum ;;
    *) sha256sum < "$1" ;;
  esac | cut -d' ' -f1
}

status=0
for f in $files; do
  if [ ! -f "$etl/$f" ] || [ ! -f "$api/$f" ]; then
    echo "MISSING    $f"
    status=1
    continue
  fi
  a=$(file_hash "$etl/$f")
  b=$(file_hash "$api/$f")
  if [ "$a" = "$b" ]; then
    echo "MATCH      $f  $a"
  else
    echo "MISMATCH   $f  etl $a  api $b"
    status=1
  fi
done

for dir in "$etl" "$api"; do
  for path in "$dir"/*; do
    case " $files " in
      *" $(basename "$path") "*) ;;
      *) echo "UNEXPECTED $path"; status=1 ;;
    esac
  done
done

[ "$status" -eq 0 ] && echo "All five canonical files match between the ETL and the API."
exit "$status"
