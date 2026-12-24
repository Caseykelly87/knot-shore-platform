"""The macro refresh (FRED, BLS, USDA ERS) runs after the grocery load and
may fail without failing it. One or two failures in a row stay a
warning; when the last three runs that tried the refresh all failed,
the job ends failed so that someone looks. Runs that skipped the
refresh do not count either way. A scheduled run also counts the runs
its own trigger started, so a backup run that succeeds each afternoon
cannot hide a refresh that fails every morning."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import daily_job
import pytest


def runs(*statuses: str | None, first_id: int = 50) -> list[dict[str, object]]:
    """Run rows, most recent first."""
    return [{"run_id": first_id - i, "macro_status": s} for i, s in enumerate(statuses)]



def test_three_failures_in_a_row_fail_the_job_and_name_the_runs() -> None:
    message = daily_job.macro_failure(runs("failed", "failed", "failed", "succeeded"))
    assert message is not None
    assert "last 3 runs" in message
    assert "50, 49, 48" in message


@pytest.mark.parametrize(
    "statuses",
    [
        ("failed",),
        ("failed", "failed"),
        ("failed", "failed", "succeeded"),
        ("succeeded", "failed", "failed", "failed"),
        ("failed", "succeeded", "failed", "failed"),
        (),
    ],
)
def test_fewer_than_three_failures_in_a_row_stay_a_warning(statuses: tuple[str, ...]) -> None:
    assert daily_job.macro_failure(runs(*statuses)) is None


def test_runs_that_skipped_the_refresh_are_not_counted() -> None:
    rows = runs("skipped", "failed", None, "failed", "skipped", "failed", "succeeded")
    message = daily_job.macro_failure(rows)
    assert message is not None
    assert "49, 47, 45" in message


def test_a_success_between_skipped_runs_breaks_the_streak() -> None:
    rows = runs("failed", "skipped", "succeeded", "failed", "failed")
    assert daily_job.macro_failure(rows) is None


def test_the_command_reads_only_runs_that_tried_the_refresh(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[str, dict[str, object] | None]] = []

    def query(sql: str, params: dict[str, object] | None = None) -> list[dict[str, object]]:
        seen.append((sql, params))
        return runs("failed", "succeeded")

    monkeypatch.setattr(daily_job, "_query", query)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("KS_RUN_TRIGGER", raising=False)
    assert daily_job.cmd_macro_check(argparse.Namespace(trigger=None)) == 0
    assert len(seen) == 1
    sql, params = seen[0]
    assert "macro_status <> 'skipped'" in sql and "ORDER BY run_id DESC" in sql
    assert "trigger" not in sql
    assert params == {"n": daily_job.MACRO_FAILURES_TO_FAIL}
    assert "1 failure" in capsys.readouterr().out


def test_the_command_fails_after_three_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = runs("failed", "failed", "failed")
    monkeypatch.setattr(daily_job, "_query", lambda sql, params=None: rows)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("KS_RUN_TRIGGER", raising=False)
    assert daily_job.main(["macro-check"]) == daily_job.EXIT_FAILED


# Dec 19 and 20, 2026: the 10:07 UTC run's refresh failed both mornings
# and the backup run's succeeded in between, so the count over every run
# read 1 each time. Most recent first.
MORNINGS_FAIL = (
    (60, "cloud-scheduler", "failed"),
    (59, "github-schedule", "succeeded"),
    (58, "cloud-scheduler", "failed"),
    (57, "github-schedule", "succeeded"),
    (56, "cloud-scheduler", "failed"),
    (55, "github-schedule", "succeeded"),
)


def stub_runs(monkeypatch: pytest.MonkeyPatch,
              history: tuple[tuple[int, str, str], ...]) -> list[dict[str, object] | None]:
    """Answer macro-check's queries from ``history`` the way the database
    would, and return the parameters of each query made."""
    seen: list[dict[str, object] | None] = []

    def query(sql: str, params: dict[str, object] | None = None) -> list[dict[str, object]]:
        seen.append(params)
        wanted = (params or {}).get("trigger")
        if wanted is not None:
            assert "trigger = :trigger" in sql
        rows = [{"run_id": run_id, "macro_status": status}
                for run_id, trigger, status in history
                if wanted is None or trigger == wanted]
        return rows[: daily_job.MACRO_FAILURES_TO_FAIL]

    monkeypatch.setattr(daily_job, "_query", query)
    return seen


def test_a_backup_success_does_not_hide_a_failure_every_morning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_runs(monkeypatch, MORNINGS_FAIL)
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("KS_RUN_TRIGGER", "cloud-scheduler")
    assert daily_job.main(["macro-check"]) == daily_job.EXIT_FAILED
    err = capsys.readouterr().err
    assert "last 3 cloud-scheduler runs" in err
    assert "60, 58, 56" in err
    lines = output.read_text(encoding="utf-8").splitlines()
    assert "macro_failures_in_a_row=1" in lines
    assert "macro_failures_in_a_row_for_trigger=3" in lines


def test_the_backup_run_between_failing_mornings_stays_green(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_runs(monkeypatch, MORNINGS_FAIL[1:])
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("KS_RUN_TRIGGER", raising=False)
    assert daily_job.main(["macro-check", "--trigger", "github-schedule"]) == 0
    assert "the last macro refresh succeeded (run 59)" in capsys.readouterr().out
    lines = output.read_text(encoding="utf-8").splitlines()
    assert "macro_failures_in_a_row=0" in lines
    assert "macro_failures_in_a_row_for_trigger=0" in lines


def test_two_failing_mornings_are_reported_and_stay_a_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    history = MORNINGS_FAIL[:4] + ((56, "cloud-scheduler", "succeeded"),)
    stub_runs(monkeypatch, history)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("KS_RUN_TRIGGER", "cloud-scheduler")
    assert daily_job.main(["macro-check"]) == 0
    out = capsys.readouterr().out
    assert "1 failure in a row" in out
    assert "2 failures in a row for cloud-scheduler runs" in out


def test_a_success_by_the_same_trigger_ends_its_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = ((61, "cloud-scheduler", "succeeded"),) + MORNINGS_FAIL
    stub_runs(monkeypatch, history)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("KS_RUN_TRIGGER", "cloud-scheduler")
    assert daily_job.main(["macro-check"]) == 0


def test_three_failures_in_a_row_still_fail_whatever_started_them(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    history = (
        (60, "cloud-scheduler", "failed"),
        (59, "github-schedule", "failed"),
        (58, "cloud-scheduler", "failed"),
        (57, "github-schedule", "succeeded"),
        (56, "cloud-scheduler", "succeeded"),
    )
    stub_runs(monkeypatch, history)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("KS_RUN_TRIGGER", "cloud-scheduler")
    assert daily_job.main(["macro-check"]) == daily_job.EXIT_FAILED
    err = capsys.readouterr().err
    assert "last 3 runs" in err and "60, 59, 58" in err


def test_a_run_by_hand_counts_every_run_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs by hand happen at no fixed time, so three of them failing
    months apart say nothing about a time of day."""
    history = (
        (60, "manual", "failed"),
        (59, "github-schedule", "succeeded"),
        (58, "manual", "failed"),
        (57, "github-schedule", "succeeded"),
        (56, "manual", "failed"),
    )
    seen = stub_runs(monkeypatch, history)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("KS_RUN_TRIGGER", "manual")
    assert daily_job.main(["macro-check"]) == 0
    assert seen == [{"n": daily_job.MACRO_FAILURES_TO_FAIL}]


def test_a_load_whose_macro_refresh_exits_1_is_still_a_green_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The ETL's macro command exits 1 when a source fails or a configured
    series loads no rows; the grocery CLI records that as macro_status
    failed and exits 0 for a good grocery load. The job must pass that on
    as a green load step, so only macro-check's streak can fail the run.
    The lines are the ETL's own events from such a run."""
    stdout = "\n".join(json.dumps(event) for event in (
        {"event": "run_started", "run_id": 7, "trigger": None},
        {"event": "macro_refresh_finished", "macro_status": "failed", "exit_code": 1},
        {"event": "run_finished", "run_id": 7, "status": "succeeded",
         "macro_status": "failed"},
    )) + "\n"
    calls: list[tuple[str, ...]] = []

    def etl(*args: str, **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(list(args), 0, stdout=stdout)

    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("KS_RUN_TRIGGER", raising=False)
    monkeypatch.setattr(daily_job, "_etl", etl)
    monkeypatch.setattr(daily_job, "_chain_rules", lambda: [])
    code = daily_job.main(["load", "--output", str(tmp_path), "--through", "2026-04-14",
                           "--with-macro"])
    assert code == 0
    assert "--with-macro" in calls[0]
    assert "run_ids=7" in output.read_text(encoding="utf-8").splitlines()
