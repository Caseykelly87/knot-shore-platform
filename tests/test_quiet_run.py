"""A scheduled run that finds nothing to load, while the API already
serves the data through its target date, has nothing for dbt to build
and no page to change: an earlier run built the marts and warmed the
pages. It skips the build and the warm-up and still checks the pages.
A run started by hand always does everything."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import daily_job
import pytest
from conftest import API, FakeHttp


def health(on_target: object) -> dict[str, object]:
    return {"grocery_pipeline": {"on_target": on_target, "data_through": "2026-12-09"}}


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
    assert daily_job.quiet_run(days, trigger, health(on_target))[0] is skip


def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, days: str,
        trigger: str = "github-schedule") -> dict[str, str]:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    args = daily_job.build_parser().parse_args(
        ["quiet-check", "--api-url", API, "--days", days, "--trigger", trigger])
    assert daily_job.COMMANDS[args.command](args) == 0
    return dict(line.partition("=")[::2] for line in out.read_text().splitlines())


def test_the_check_reads_the_apis_health_and_says_skip(
    http: FakeHttp, sleeps: list[float], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    http.on(API + "/health", (200, {}, json.dumps(health(True))))
    assert run(tmp_path, monkeypatch, "0")["skip_build"] == "true"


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
    assert daily_job.quiet_run(None, "github-schedule", health(True))[0] is False
    assert isinstance(daily_job.build_parser().parse_args(
        ["quiet-check", "--api-url", API, "--days", "", "--trigger", "manual"]),
        argparse.Namespace)
