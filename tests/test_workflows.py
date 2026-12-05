"""Properties of the daily workflow that an edit could lose without any
other check noticing."""

from __future__ import annotations

from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def test_the_daily_workflow_builds_the_marts_incrementally() -> None:
    """The dbt step builds only what a load changed. A --full-refresh in the
    daily job would rebuild every mart from the whole history each run, which
    is what the incremental models exist to avoid; it is a manual repair."""
    lines = (WORKFLOWS / "daily-pipeline.yml").read_text(encoding="utf-8").splitlines()
    builds = [line for line in lines if "run_dbt.py build" in line]
    assert builds, "the daily workflow has no dbt build step"
    assert all("full-refresh" not in line for line in builds)


def test_no_workflow_runs_a_full_refresh() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        commands = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if "--full-refresh" in line and not line.lstrip().startswith("#")
        ]
        assert commands == [], f"{path.name}: {commands}"
