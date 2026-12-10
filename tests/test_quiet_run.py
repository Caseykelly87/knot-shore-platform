"""A scheduled run that finds nothing to load, while the API already
serves the data through its target date, the run before it succeeded
and every mart is built from the newest load, has nothing for dbt to
build and no page to change. It skips the build and the warm-up and
still checks the pages. Anything less, such as an earlier run that
loaded the day and then failed in dbt or the warm-up, and the backup
run does everything, as it must to repair it. A run started by hand
always does everything."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import daily_job
import pytest
from conftest import API, FakeHttp

THIS_RUN = 31
MARTS = ("dashboard_summary", "store_summary", "department_summary", "exception_list",
         "dim_store")


def health(on_target: object = True, previous: str = "succeeded",
           behind: tuple[str, ...] = ()) -> dict[str, object]:
    """/health as the API answers it after this run's load: this run's
    own row first, then the run before it."""
    return {"grocery_pipeline": {
        "on_target": on_target, "data_through": "2026-12-09",
        "recent_runs": [{"run_id": THIS_RUN, "status": "succeeded"},
                        {"run_id": THIS_RUN - 1, "status": previous}],
        "marts": {name: {"readable": True, "current": name not in behind}
                  for name in MARTS},
    }}


@pytest.mark.parametrize(("days", "trigger", "on_target", "skip"), [
    (0, "github-schedule", True, True),
    (0, "cloud-scheduler", True, True),
    # Something to load: the marts and pages must follow it.
    (1, "github-schedule", True, False),
    # Nothing new, but the API is behind its target: build and warm.
    (0, "github-schedule", False, False),
    # Files mode answers null; only a plain true counts.
    (0, "github-schedule", None, False),
    # By hand: the operator asked for the whole run.
    (0, "manual", True, False),
])
def test_when_a_run_skips_the_build_and_the_warm_up(
    days: int, trigger: str, on_target: object, skip: bool
) -> None:
    assert daily_job.quiet_run(days, trigger, health(on_target), THIS_RUN)[0] is skip


@pytest.mark.parametrize("previous", ["failed", "running", "abandoned"])
def test_a_run_after_one_that_did_not_succeed_does_everything(previous: str) -> None:
    # The 10:07 run loaded the day, then failed in dbt or the warm-up:
    # the backup finds nothing to load and the API on target, and must
    # still build and warm.
    skip, reason = daily_job.quiet_run(0, "github-schedule", health(previous=previous),
                                       THIS_RUN)
    assert skip is False
    assert f"run {THIS_RUN - 1}" in reason and previous in reason


def test_a_mart_behind_the_newest_load_means_a_build() -> None:
    skip, reason = daily_job.quiet_run(0, "github-schedule",
                                       health(behind=("store_summary",)), THIS_RUN)
    assert skip is False
    assert "store_summary" in reason


def test_without_its_own_run_id_a_run_does_everything() -> None:
    # The previous run is the newest one that is not this run's own.
    assert daily_job.quiet_run(0, "github-schedule", health(), None)[0] is False


def test_a_health_answer_without_marts_or_runs_means_the_whole_run() -> None:
    bare = {"grocery_pipeline": {"on_target": True, "data_through": "2026-12-09"}}
    assert daily_job.quiet_run(0, "github-schedule", bare, THIS_RUN)[0] is False


def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, days: str,
        trigger: str = "github-schedule") -> dict[str, str]:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    args = daily_job.build_parser().parse_args(
        ["quiet-check", "--api-url", API, "--days", days, "--trigger", trigger,
         "--run-id", str(THIS_RUN)])
    assert daily_job.COMMANDS[args.command](args) == 0
    return dict(line.partition("=")[::2] for line in out.read_text().splitlines())


def test_the_check_reads_the_apis_health_and_says_skip(
    http: FakeHttp, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    http.on(API + "/health", (200, {}, json.dumps(health())))
    assert run(tmp_path, monkeypatch, "0")["skip_build"] == "true"


def test_the_check_after_a_failed_run_says_run_everything(
    http: FakeHttp, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    http.on(API + "/health", (200, {}, json.dumps(health(previous="failed"))))
    assert run(tmp_path, monkeypatch, "0")["skip_build"] == "false"


def test_a_run_with_dates_does_not_ask_the_api(
    http: FakeHttp, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(tmp_path, monkeypatch, "3")["skip_build"] == "false"
    assert http.calls == []


def test_an_api_that_does_not_answer_means_the_whole_run(
    http: FakeHttp, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAILY_JOB_RETRY_DELAYS", "1")
    http.on(API + "/health", (500, {}, "error"))
    assert run(tmp_path, monkeypatch, "0")["skip_build"] == "false"


def test_the_parser_takes_an_empty_day_count_as_no_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A plan step that did not run leaves days empty: never skip then.
    assert daily_job.quiet_run(None, "github-schedule", health(), THIS_RUN)[0] is False
    assert isinstance(daily_job.build_parser().parse_args(
        ["quiet-check", "--api-url", API, "--days", "", "--trigger", "manual"]),
        argparse.Namespace)
