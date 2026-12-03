"""The macro refresh (FRED, BLS, USDA ERS) runs after the grocery load and
may fail without failing it. One or two failures in a row stay a
warning; when the last three runs that tried the refresh all failed,
the job ends failed so that someone looks. Runs that skipped the
refresh do not count either way."""

from __future__ import annotations

import argparse

import daily_job
import pytest


def runs(*statuses: str | None, first_id: int = 50) -> list[dict[str, object]]:
    """Run rows, most recent first."""
    return [{"run_id": first_id - i, "macro_status": s} for i, s in enumerate(statuses)]


def test_the_threshold_is_three_failures() -> None:
    assert daily_job.MACRO_FAILURES_TO_FAIL == 3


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
    assert daily_job.cmd_macro_check(argparse.Namespace()) == 0
    sql, params = seen[0]
    assert "macro_status <> 'skipped'" in sql and "ORDER BY run_id DESC" in sql
    assert params == {"n": daily_job.MACRO_FAILURES_TO_FAIL}
    assert "1 failure" in capsys.readouterr().out


def test_the_command_fails_after_three_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = runs("failed", "failed", "failed")
    monkeypatch.setattr(daily_job, "_query", lambda sql, params=None: rows)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert daily_job.main(["macro-check"]) == daily_job.EXIT_FAILED
