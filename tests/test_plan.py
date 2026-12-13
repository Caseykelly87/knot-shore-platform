"""The rules of ``daily_job.py plan``: a manual range is replaced only
when both bounds are given, in order, and no later than yesterday in
America/Chicago; with no range, the ETL's pending dates are filled up
to the given day or yesterday."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import date
from pathlib import Path

import daily_job
import pytest

YESTERDAY = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def fixed_yesterday(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daily_job, "yesterday", lambda: YESTERDAY)


@pytest.fixture
def no_etl(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Fails the test if the ETL is asked for pending dates."""
    calls: list[tuple[str, ...]] = []

    def etl(*args: str, **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        raise AssertionError("a manual range must not ask the ETL for pending dates")

    monkeypatch.setattr(daily_job, "_etl", etl)
    return calls


def plan(*argv: str) -> int:
    args = daily_job.build_parser().parse_args(["plan", *argv])
    return daily_job.cmd_plan(args)


@pytest.mark.parametrize("argv", [["--start", "2026-12-01"], ["--end", "2026-12-01"]])
def test_one_bound_alone_is_refused(argv: list[str], no_etl: list[tuple[str, ...]]) -> None:
    with pytest.raises(daily_job.JobError, match="give both start and end, or neither"):
        plan(*argv)


def test_an_end_before_the_start_is_refused(no_etl: list[tuple[str, ...]]) -> None:
    with pytest.raises(daily_job.JobError, match="end 2026-12-01 is before start 2026-12-02"):
        plan("--start", "2026-12-02", "--end", "2026-12-01")


def test_an_end_after_yesterday_is_refused(no_etl: list[tuple[str, ...]]) -> None:
    with pytest.raises(daily_job.JobError, match="after yesterday \\(2026-12-10\\)"):
        plan("--start", "2026-12-09", "--end", "2026-12-11")


def test_a_range_ending_yesterday_is_replaced_whole(
    no_etl: list[tuple[str, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert plan("--start", "2026-12-08", "--end", "2026-12-10") == 0
    expected = {"mode": "replace", "start": "2026-12-08", "end": "2026-12-10",
                "days": 3, "through": "2026-12-10"}
    assert json.loads(capsys.readouterr().out) == expected
    assert output.read_text(encoding="utf-8").splitlines() == [
        f"{key}={value}" for key, value in expected.items()
    ]


def test_a_single_day_range_is_one_day(no_etl: list[tuple[str, ...]],
                                       capsys: pytest.CaptureFixture[str]) -> None:
    plan("--start", "2026-12-10", "--end", "2026-12-10")
    assert json.loads(capsys.readouterr().out)["days"] == 1


def _pending(
    payload: dict[str, object], seen: list[tuple[str, ...]]
) -> Callable[..., subprocess.CompletedProcess[str]]:
    def etl(*args: str, **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        out = '{"event": "log line"}\n' + json.dumps(payload) + "\n"
        return subprocess.CompletedProcess(list(args), 0, stdout=out)
    return etl


@pytest.mark.parametrize(("argv", "through"), [([], "2026-12-10"),
                                               (["--through", "2026-12-05"], "2026-12-05")])
def test_without_a_range_the_pending_dates_are_filled(
    argv: list[str], through: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[str, ...]] = []
    pending = {"start": "2026-12-04", "end": through, "days": 2}
    monkeypatch.setattr(daily_job, "_etl", _pending(pending, seen))
    assert plan(*argv) == 0
    assert seen == [("src.grocery_cli", "pending-dates", "--through", through)]
    assert json.loads(capsys.readouterr().out) == {"mode": "gap-fill", **pending,
                                                   "through": through}


def test_a_failed_pending_dates_call_stops_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    def etl(*args: str, **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 2, stdout="")

    monkeypatch.setattr(daily_job, "_etl", etl)
    with pytest.raises(daily_job.JobError, match="pending-dates exited 2"):
        plan()
