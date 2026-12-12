#!/bin/sh
# Compares every /summary answer of a running API over the frozen window
# with the snapshot manifest recorded for that chain and window, by a
# fresh export with the API's own scripts/export_summary_snapshots.py
# (which writes the same manifest for the same answers):
#
#   reference-8, 2024-01-01..2025-12-31  docker/snapshots/reference-8/manifest.json
#   knot-shore, 2024-01-01..2025-12-31   the portal's fixtures/api-snapshots, which
#                                        its offline mode replays
#
# Any other chain or window has no recorded manifest; the script says so
# and exits 0. compose.yml's frozen-window-checks service runs it. The
# byte-identity workflow compares the portal's manifest with the pinned
# API on its bundled files on every pin change, without the stack.
#
#   check_snapshots.sh <api url>
#
# Reads KS_CHAIN, KS_WINDOW_START and FROZEN_THROUGH, and the folders
# PLATFORM_SNAPSHOTS, PORTAL_SNAPSHOTS and API_SCRIPTS (defaults: the
# service's mount points). POSIX sh and the Python standard library.
set -eu

api_url=${1:?usage: check_snapshots.sh <api url>}
platform=${PLATFORM_SNAPSHOTS:-/platform-snapshots}
portal=${PORTAL_SNAPSHOTS:-/portal-snapshots}
scripts=${API_SCRIPTS:-/api-scripts}
python=${PYTHON:-python}
window="$KS_WINDOW_START..$FROZEN_THROUGH"

case "$KS_CHAIN $window" in
  "reference-8 2024-01-01..2025-12-31") manifest=$platform/reference-8/manifest.json ;;
  "knot-shore 2024-01-01..2025-12-31") manifest=$portal/manifest.json ;;
  *)
    echo "snapshot check: no manifest is recorded for $KS_CHAIN over $window; not compared"
    exit 0
    ;;
esac
[ -f "$manifest" ] || { echo "snapshot check: $manifest is missing"; exit 1; }

fresh=$(mktemp -d)
trap 'rm -rf "$fresh"' EXIT
"$python" "$scripts/export_summary_snapshots.py" --out "$fresh" --base-url "$api_url" >/dev/null
"$python" - "$fresh/manifest.json" "$manifest" <<'PY'
import json
import sys

fresh, recorded = (json.load(open(path, encoding="utf-8")) for path in sys.argv[1:3])
if fresh != recorded:
    new = {f["path"]: f["sha256"] for f in fresh.get("files", [])}
    old = {f["path"]: f["sha256"] for f in recorded.get("files", [])}
    changed = sorted(p for p in new.keys() | old.keys() if new.get(p) != old.get(p))
    print("snapshot check: the API's answers differ from " + sys.argv[2]
          + (": " + ", ".join(changed) if changed else " (outside the files)"))
    sys.exit(1)
PY
echo "snapshot check: $manifest matches a fresh export ($KS_CHAIN, $window)"
