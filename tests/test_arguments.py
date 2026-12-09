"""Command-line parsing of scripts/daily_job.py: what each command
requires, and that dates are checked before any step runs."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import daily_job
import pytest


def parse(*argv: str) -> argparse.Namespace:
    return daily_job.build_parser().parse_args(list(argv))


def test_dates_are_parsed_as_dates() -> None:
    args = parse("plan", "--start", "2026-01-01", "--end", "2026-01-03")
    assert (args.command, args.start, args.end, args.through) == (
        "plan", date(2026, 1, 1), date(2026, 1, 3), None
    )


@pytest.mark.parametrize("bad", ["2026-13-01", "01/02/2026", "yesterday", ""])
def test_a_date_that_is_not_iso_is_refused_before_anything_runs(
    bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        parse("plan", "--through", bad)
    assert stop.value.code == 2
    assert "expected YYYY-MM-DD" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["load", "--output", "out"],  # no --through
        ["load", "--through", "2026-01-03"],  # no --output
        ["replace", "--output", "out", "--start", "2026-01-01"],  # no --end
        ["generate", "--start", "2026-01-01", "--end", "2026-01-03"],  # no --output
        ["revalidate", "--api-url", "a"],  # no --portal-url
        ["revalidate", "--portal-url", "p"],  # no --api-url
        ["verify", "--api-url", "a", "--portal-url", "p"],  # no --through
        ["mark-failed"],  # no --reason
        [],  # no command
    ],
)
def test_required_arguments_are_enforced(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        parse(*argv)
    assert stop.value.code == 2


def test_the_macro_refresh_is_opt_in_for_loads() -> None:
    assert parse("load", "--output", "o", "--through", "2026-01-03").with_macro is False
    loaded = parse("load", "--output", "o", "--through", "2026-01-03", "--with-macro")
    assert loaded.with_macro is True
    assert loaded.output == Path("o")


def test_verify_takes_an_optional_run_id_as_an_integer() -> None:
    args = parse("verify", "--api-url", "a", "--portal-url", "p", "--through", "2026-01-03",
                 "--run-id", "41")
    assert args.run_id == 41


def test_every_parsed_command_has_a_handler() -> None:
    sub = next(
        action for action in daily_job.build_parser()._actions
        if action.dest == "command"
    )
    assert sub.choices is not None
    assert set(sub.choices) == set(daily_job.COMMANDS)


def test_a_job_error_exits_1_and_a_busy_lock_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed(_: object) -> int:
        raise daily_job.JobError("it broke")

    def busy(_: object) -> int:
        raise daily_job.BusyError("someone else is loading")

    monkeypatch.setitem(daily_job.COMMANDS, "counts", failed)
    assert daily_job.main(["counts"]) == daily_job.EXIT_FAILED == 1
    monkeypatch.setitem(daily_job.COMMANDS, "counts", busy)
    assert daily_job.main(["counts"]) == daily_job.EXIT_BUSY == 3
    assert "daily_job counts: someone else is loading" in capsys.readouterr().err
