"""check_byte_identity.sh compares each copy with the file it copies, like
with like: the ETL commits the reference chain's canonical files and the
API bundles the live chain's, so the two folders are different chains and
are never compared with each other. Each set is compared with a fresh
build of its own chain (``--rebuild``), here with stand-in sim and ETL
interpreters that write files whose content names the chain and seed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import BASH, NO_BASH_REASON, bash_path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_byte_identity.sh"
FILES = ("store_daily_metrics.parquet", "department_daily_metrics.parquet",
         "anomaly_flags.parquet", "dim_stores.parquet", "detection_quality.json")
pytestmark = pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)

# Stand-in sim: init writes a manifest naming the chain and seed into the
# output folder; backfill checks the window it was asked for (the frozen
# window, or the time-based holdout's later tree) and adds it to the
# manifest.
SIM = """#!/usr/bin/env bash
set -e
[ "$1" = -m ] && [ "$2" = knot_shore ] || exit 9
cmd=$3; shift 3
while [ $# -gt 0 ]; do
  case $1 in
    --chain) chain=$2; shift 2 ;;
    --seed) seed=$2; shift 2 ;;
    --output) out=$2; shift 2 ;;
    --start-date) start=$2; shift 2 ;;
    --days) days=$2; shift 2 ;;
    *) exit 8 ;;
  esac
done
mkdir -p "$out"
case $cmd in
  init) echo "$chain $seed" > "$out/manifest" ;;
  backfill)
    case "$start $days" in
      "2024-01-01 731" | "2025-12-02 729") echo "$start+$days" >> "$out/manifest" ;;
      *) exit 7 ;;
    esac ;;
  *) exit 6 ;;
esac
"""

# Stand-in ETL: build_canonical_fixtures.py writes the five files, each
# holding the training tree's chain and seed, the rules file it was
# given (or "default"), the holdout tree's seed, and the later tree's seed
# and window with the scored window and the last fitted date.
ETL = """#!/usr/bin/env bash
set -e
[ "$1" = scripts/build_canonical_fixtures.py ] || exit 9
shift
rules=default
while [ $# -gt 0 ]; do
  case $1 in
    --sim-output-root) train=$2; shift 2 ;;
    --output-dir) out=$2; shift 2 ;;
    --rules-path) rules=$2; shift 2 ;;
    --training-seed|--holdout-seed) shift 2 ;;
    --holdout-sim-output-root) holdout=$2; shift 2 ;;
    --time-holdout-sim-output-root) later=$2; shift 2 ;;
    --time-holdout-start) scored_start=$2; shift 2 ;;
    --time-holdout-end) scored_end=$2; shift 2 ;;
    --fitted-through) fitted=$2; shift 2 ;;
    *) exit 8 ;;
  esac
done
mkdir -p "$out"
holdout_seed=$(head -n 1 "$holdout/manifest" | cut -d' ' -f2)
later_tree=$(head -n 1 "$later/manifest" | cut -d' ' -f2)@$(sed -n 2p "$later/manifest")
for f in store_daily_metrics.parquet department_daily_metrics.parquet \\
    anomaly_flags.parquet dim_stores.parquet detection_quality.json; do
  printf '%s %s %s %s %s %s..%s %s\\n' "$f" "$(head -n 1 "$train/manifest")" "$rules" \\
    "$holdout_seed" "$later_tree" "$scored_start" "$scored_end" "$fitted" > "$out/$f"
done
"""


def content(name: str, chain: str, rules: str) -> str:
    return f"{name} {chain} 42 {rules} 43 42@2025-12-02+729 2026-12-01..2027-11-30 2026-11-30\n"


def write(path: Path, text: str) -> None:
    """LF line endings on every platform. The script hashes the .parquet
    files as bytes, so a fixture Python wrote with CRLF on Windows would
    differ from the LF bytes the stand-in ETL writes."""
    path.write_text(text, encoding="utf-8", newline="\n")


def repo(tmp_path: Path, api_chain: str = "knot-shore") -> Path:
    """A platform checkout with the script and the submodule files it reads:
    the ETL's reference-8 canonical files and the API's knot-shore fixtures,
    each as the stand-ins would build them."""
    root = tmp_path / "platform"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / SCRIPT.name)
    etl = root / "services" / "etl"
    (etl / "data" / "processed" / "canonical").mkdir(parents=True)
    (etl / "src").mkdir()
    write(etl / "src" / "grocery_load.py", 'CANONICAL_CHAIN_ID = "reference-8"\n')
    rules = "config/chains/knot-shore/detection_rules.yaml"
    (etl / "config" / "chains" / "knot-shore").mkdir(parents=True)
    write(etl / rules, "rules: {}\n")
    api = root / "services" / "api"
    (api / "app" / "fixtures").mkdir(parents=True)
    (api / "tests" / "contracts").mkdir(parents=True)
    write(api / "tests" / "contracts" / "etl_contract.json", json.dumps(
        {"fixtures": {"chain_id": api_chain, "detection_rules": {"file": rules}}}))
    for name in FILES:
        write(etl / "data" / "processed" / "canonical" / name,
              content(name, "reference-8", "default"))
        write(api / "app" / "fixtures" / name, content(name, "knot-shore", rules))
    write(api / "openapi.json", "{}\n")
    (root / "services" / "portal" / "openapi").mkdir(parents=True)
    write(root / "services" / "portal" / "openapi" / "economic-data-api.json", "{}\n")
    return root


def run(root: Path, *args: str, stand_ins: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("SIM_PYTHON", "ETL_PYTHON")}
    env["PATH"] = bash_path(env)
    if stand_ins:
        bin_dir = root.parent / "bin"
        bin_dir.mkdir(exist_ok=True)
        for name, body in (("sim-python", SIM), ("etl-python", ETL)):
            path = bin_dir / name
            path.write_text(body, newline="\n")
            path.chmod(0o755)
        env |= {"SIM_PYTHON": str(bin_dir / "sim-python"),
                "ETL_PYTHON": str(bin_dir / "etl-python")}
    assert BASH is not None
    return subprocess.run([BASH, str(root / "scripts" / SCRIPT.name), *args], env=env,
                          text=True, capture_output=True, timeout=120, check=False)


def test_the_two_chains_files_are_not_compared_with_each_other(tmp_path: Path) -> None:
    done = run(repo(tmp_path), stand_ins=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "MISMATCH" not in done.stdout
    assert "ETL canonical files (reference-8): the five files" in done.stdout
    assert "API fixtures (knot-shore): the five files" in done.stdout
    assert "MATCH      openapi.json" in done.stdout


def test_a_file_outside_the_set_still_fails(tmp_path: Path) -> None:
    root = repo(tmp_path)
    write(root / "services" / "api" / "app" / "fixtures" / "extra.parquet", "x")
    done = run(root, stand_ins=False)
    assert done.returncode == 1
    assert "UNEXPECTED" in done.stdout and "extra.parquet" in done.stdout


def test_a_missing_file_still_fails(tmp_path: Path) -> None:
    root = repo(tmp_path)
    (root / "services" / "etl" / "data" / "processed" / "canonical" / "dim_stores.parquet").unlink()
    done = run(root, stand_ins=False)
    assert done.returncode == 1
    assert "MISSING    reference-8 dim_stores.parquet" in done.stdout


def test_rebuild_compares_each_chain_with_its_own_copy(tmp_path: Path) -> None:
    done = run(repo(tmp_path), "--rebuild")
    assert done.returncode == 0, done.stdout + done.stderr
    for name in FILES:
        assert f"MATCH      reference-8 {name} (rebuilt = ETL" in done.stdout
        assert f"MATCH      knot-shore {name} (rebuilt = API" in done.stdout


def test_rebuild_names_the_chain_and_file_that_differ(tmp_path: Path) -> None:
    root = repo(tmp_path)
    write(root / "services" / "api" / "app" / "fixtures" / "anomaly_flags.parquet", "old")
    done = run(root, "--rebuild")
    assert done.returncode == 1
    assert "MISMATCH   knot-shore anomaly_flags.parquet" in done.stdout
    assert "MATCH      reference-8 anomaly_flags.parquet" in done.stdout


def test_rebuild_needs_both_interpreters(tmp_path: Path) -> None:
    done = run(repo(tmp_path), "--rebuild", stand_ins=False)
    assert done.returncode == 2
    assert "SIM_PYTHON" in done.stderr and "ETL_PYTHON" in done.stderr


def with_profiles(root: Path, api_copy: str = "profile,display_order\nsuburban-family,1\n",
                  etl_file: str = "profile,display_order\nsuburban-family,1\n") -> Path:
    """The API bundles a copy of the ETL's trade-area profiles file next to
    its fixtures; it orders trade areas by it in file mode."""
    profiles = root / "services" / "etl" / "config" / "profiles"
    profiles.mkdir(parents=True)
    write(profiles / "trade_area_profiles.csv", etl_file)
    write(root / "services" / "api" / "app" / "fixtures" / "trade_area_profiles.csv",
        api_copy)
    return root


def test_the_apis_profiles_copy_is_allowed_and_compared_with_the_etls(tmp_path: Path) -> None:
    done = run(with_profiles(repo(tmp_path)), stand_ins=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "UNEXPECTED" not in done.stdout
    assert "MATCH      trade_area_profiles.csv" in done.stdout


def test_a_profiles_copy_that_differs_from_the_etls_fails(tmp_path: Path) -> None:
    root = with_profiles(repo(tmp_path), api_copy="profile,display_order\nsuburban-family,2\n")
    done = run(root, stand_ins=False)
    assert done.returncode == 1
    assert "MISMATCH   trade_area_profiles.csv" in done.stdout


def test_a_profiles_copy_with_windows_line_ends_still_matches(tmp_path: Path) -> None:
    root = with_profiles(repo(tmp_path),
                         api_copy="profile,display_order\r\nsuburban-family,1\r\n")
    done = run(root, stand_ins=False)
    assert done.returncode == 0, done.stdout + done.stderr
