#!/usr/bin/env python3
"""Check the platform README and compose file against the pinned services.

Each fact is read from its source in the checked-out submodules, never
from a number typed into this script:

1. Detection rules: every rule id in the ETL's ``src/schemas.py``
   ``RULE_IDS`` is named in the README.
2. Canonical counts: the flag total and the store-day row count in the
   ETL's committed ``detection_quality.json`` appear in the README.
3. Date window: the sim CLI's default backfill window (end date and day
   count in ``cli.py``) appears in the README, both the sim Dockerfile
   and the holdout sim run in ``compose.yml`` generate exactly that
   window, and the ETL Dockerfile loads exactly that window into the
   database.
4. API paths: every ``*_PATH`` setting the API reads for a grocery file
   is set in ``compose.yml``.
5. About pages: every ``/about/<page>`` the README links exists as a
   route in the portal.
6. Sim pins: the numeric library pins in the sim Dockerfile equal
   ``docker/requirements-sim-engine.txt``, which the daily image and the
   daily workflow install.
7. Pages to warm: ``PAGES_TO_WARM`` in ``scripts/daily_job.py`` equals
   the list the pinned portal exports from ``lib/warm-pages.ts``.

Standard library only. Run from anywhere; exits 0 when every check holds
and 1, listing each failure, otherwise.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICES = ROOT / "services"
README = ROOT / "README.md"
COMPOSE = ROOT / "compose.yml"
SIM_DOCKERFILE = ROOT / "docker" / "sim-engine.Dockerfile"
ETL_DOCKERFILE = ROOT / "docker" / "etl.Dockerfile"
SIM_PINS = ROOT / "docker" / "requirements-sim-engine.txt"
DAILY_JOB = ROOT / "scripts" / "daily_job.py"
PORTAL_WARM_PAGES = SERVICES / "portal" / "lib" / "warm-pages.ts"

ETL_SCHEMAS = SERVICES / "etl" / "src" / "schemas.py"
ETL_QUALITY = SERVICES / "etl" / "data" / "processed" / "canonical" / "detection_quality.json"
SIM_CLI = SERVICES / "sim-engine" / "src" / "knot_shore" / "cli.py"
API_CONFIG = SERVICES / "api" / "app" / "core" / "config.py"
PORTAL_ABOUT = SERVICES / "portal" / "app" / "about"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _module_constant(path: Path, name: str) -> object:
    """Value of a top-level ``NAME = <literal>`` or annotated assignment."""
    for node in ast.parse(_read(path)).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name) and target.id == name:
            return ast.literal_eval(value)
    raise LookupError(f"{name} not found in {path}")


def _string_list(value: object, name: str) -> list[str]:
    """A constant that must be a list or tuple of strings."""
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{name} is not a list of strings")
    return list(value)


def check_rules(readme: str, failures: list[str]) -> None:
    rule_ids = _string_list(_module_constant(ETL_SCHEMAS, "RULE_IDS"), "RULE_IDS")
    for rule_id in rule_ids:
        if f"`{rule_id}`" not in readme:
            failures.append(f"[rules] README does not name `{rule_id}` (ETL RULE_IDS)")


def check_counts(readme: str, failures: list[str]) -> None:
    quality = json.loads(_read(ETL_QUALITY))
    for key in ("total_flags", "total_metric_rows"):
        stated = f"{quality[key]:,}"
        if not re.search(rf"(?<![\d,]){re.escape(stated)}(?![\d,])", readme):
            failures.append(
                f"[counts] README does not cite {key} = {stated} "
                f"(ETL detection_quality.json)"
            )


def check_window(readme: str, failures: list[str]) -> None:
    source = _read(SIM_CLI)
    end = re.search(r"^DEFAULT_BACKFILL_END_DATE = date\((\d+), (\d+), (\d+)\)", source, re.M)
    days = re.search(r"^DEFAULT_BACKFILL_DAYS = (\d+)", source, re.M)
    if not end or not days:
        failures.append("[window] sim cli.py default backfill window not found")
        return
    end_date = date(*(int(part) for part in end.groups()))
    day_count = int(days.group(1))
    start_date = end_date - timedelta(days=day_count - 1)
    for text in (start_date.isoformat(), end_date.isoformat()):
        if text not in readme:
            failures.append(f"[window] README does not state the sim window date {text}")
    dockerfile = _read(SIM_DOCKERFILE)
    wanted = f"--start-date {start_date.isoformat()} --days {day_count}"
    if wanted not in dockerfile:
        failures.append(f"[window] sim-engine.Dockerfile does not run backfill {wanted}")
    if wanted not in _read(COMPOSE):
        failures.append(
            f"[window] the holdout sim run in compose.yml does not run backfill {wanted}"
        )
    load = f"--start {start_date.isoformat()} --end {end_date.isoformat()}"
    if load not in _read(ETL_DOCKERFILE):
        failures.append(f"[window] etl.Dockerfile does not load {load} into the database")


def check_api_paths(failures: list[str]) -> None:
    settings = re.findall(r'GroceryFile\(\s*"(\w+_PATH)"', _read(API_CONFIG))
    if not settings:
        failures.append("[compose] no GroceryFile settings found in the API config")
    compose = _read(COMPOSE)
    for setting in settings:
        if not re.search(rf"^\s+{setting}:\s*\S", compose, re.M):
            failures.append(f"[compose] {setting} (API grocery file) is not set in compose.yml")


def check_about_pages(readme: str, failures: list[str]) -> None:
    for page in sorted(set(re.findall(r"/about/([a-z-]+)", readme))):
        if not (PORTAL_ABOUT / page / "page.tsx").is_file():
            failures.append(f"[about] README links /about/{page}, which the portal does not have")


def check_sim_pins(failures: list[str]) -> None:
    pin = re.compile(r"\b([A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+)")
    in_file = {
        line.split("#", 1)[0].strip()
        for line in _read(SIM_PINS).splitlines()
        if line.split("#", 1)[0].strip()
    }
    in_dockerfile = set(pin.findall(_read(SIM_DOCKERFILE)))
    if not in_file:
        failures.append("[pins] docker/requirements-sim-engine.txt lists no pins")
    if in_file != in_dockerfile:
        failures.append(
            "[pins] sim-engine.Dockerfile pins "
            f"{sorted(in_dockerfile)} differ from requirements-sim-engine.txt {sorted(in_file)}"
        )


def check_warm_pages(failures: list[str]) -> None:
    source = _read(PORTAL_WARM_PAGES)
    block = re.search(r"PAGES_TO_WARM\s*=\s*\[(.*?)\]", source, re.S)
    if not block:
        failures.append("[pages] PAGES_TO_WARM not found in the portal's lib/warm-pages.ts")
        return
    portal = re.findall(r'"([^"]+)"', block.group(1))
    ours = _string_list(_module_constant(DAILY_JOB, "PAGES_TO_WARM"), "PAGES_TO_WARM")
    if portal != ours:
        failures.append(
            f"[pages] daily_job.py PAGES_TO_WARM {ours} differs from the portal's {portal}"
        )


def main() -> int:
    readme = _read(README)
    failures: list[str] = []
    checks = (
        lambda: check_rules(readme, failures),
        lambda: check_counts(readme, failures),
        lambda: check_window(readme, failures),
        lambda: check_api_paths(failures),
        lambda: check_about_pages(readme, failures),
        lambda: check_sim_pins(failures),
        lambda: check_warm_pages(failures),
    )
    for check in checks:
        try:
            check()
        except (OSError, LookupError, ValueError) as exc:
            failures.append(f"[source] {exc} (is every submodule checked out?)")

    if failures:
        print("Platform README guard FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(
        "Platform README guard passed: rules, canonical counts, sim window, API paths, "
        "about pages, sim pins and pages to warm match the pinned services."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
