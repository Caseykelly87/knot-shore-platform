"""scripts/rehearsal_figures.py: change one store-day's sales in a sim
output folder, and read the dashboard's total and the source that
answered it. The rehearsal uses it to re-load a date with a new figure."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import rehearsal_figures as figures

HEADER = (
    "date_key,store_id,gross_sales_total,net_sales_total,transactions_total,"
    "labor_cost,labor_cost_pct"
)
ROWS = [
    "2026-01-02,1,112239.59,111015.28,2779,12305.0,0.1108",
    "2026-01-02,2,127602.98,126418.99,3104,14269.51,0.1129",
]


def write_day(root: Path, day: str = "2026-01-02") -> Path:
    folder = root / "daily" / day[:4] / day[5:7] / day[8:10]
    folder.mkdir(parents=True)
    path = folder / "store_summary.csv"
    path.write_text("\n".join([HEADER, *ROWS]) + "\n", encoding="utf-8", newline="\n")
    return path


def test_bump_raises_one_stores_gross_and_net_sales_and_nothing_else(tmp_path: Path) -> None:
    path = write_day(tmp_path)
    new_net = figures.bump_store_net_sales(tmp_path, "2026-01-02", 1, "1000")
    assert new_net == "112015.28"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    assert lines[1] == "2026-01-02,1,113239.59,112015.28,2779,12305.0,0.1108"
    assert lines[2] == ROWS[1]


def test_bump_keeps_unix_line_endings_and_the_final_newline(tmp_path: Path) -> None:
    path = write_day(tmp_path)
    figures.bump_store_net_sales(tmp_path, "2026-01-02", 2, "0.01")
    data = path.read_bytes()
    assert b"\r" not in data and data.endswith(b"\n")


def test_bump_refuses_a_store_that_is_not_in_the_file(tmp_path: Path) -> None:
    write_day(tmp_path)
    with pytest.raises(SystemExit, match="store 9"):
        figures.bump_store_net_sales(tmp_path, "2026-01-02", 9, "1000")


def test_bump_refuses_a_missing_day(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="2026-01-05"):
        figures.bump_store_net_sales(tmp_path, "2026-01-05", 1, "1000")


class Api:
    def __init__(self, total: float, source: str) -> None:
        self.total, self.source = total, source
        self.calls = 0

    def __call__(self, url: str) -> tuple[int, Any]:
        self.calls += 1
        assert url.endswith("/summary/dashboard")
        return 200, {"totals": {"total_sales": self.total}, "served_from": self.source}


def test_the_dashboard_total_and_source_are_read() -> None:
    assert figures.dashboard(Api(123.45, "landing"), "http://api") == ("123.45", "landing")


def test_require_passes_when_total_and_source_match() -> None:
    assert figures.require(Api(10.5, "mart"), "http://api", "10.50", "mart") == []


def test_require_reports_a_total_that_differs() -> None:
    problems = figures.require(Api(10.5, "landing"), "http://api", "11.50", "landing")
    assert len(problems) == 1 and "10.5" in problems[0] and "11.50" in problems[0]


def test_require_reports_the_wrong_source() -> None:
    problems = figures.require(Api(10.5, "landing"), "http://api", "10.50", "mart")
    assert len(problems) == 1 and "served_from" in problems[0] and "landing" in problems[0]


class Clock:
    def __init__(self, on_sleep: Any) -> None:
        self.now, self.sleeps, self.on_sleep = 0.0, 0, on_sleep

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        self.on_sleep(self.sleeps)


def test_require_waits_for_the_source_but_never_for_the_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = Api(10.5, "landing")
    clock = Clock(lambda n: setattr(api, "source", "mart") if n == 2 else None)
    monkeypatch.setattr(figures.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(figures.time, "sleep", clock.sleep)
    assert figures.require(api, "http://api", "10.50", "mart", wait=60, interval=5) == []
    assert clock.sleeps == 2

    wrong = Api(9.0, "landing")
    clock2 = Clock(lambda n: None)
    monkeypatch.setattr(figures.time, "monotonic", clock2.monotonic)
    monkeypatch.setattr(figures.time, "sleep", clock2.sleep)
    assert figures.require(wrong, "http://api", "10.50", "mart", wait=60, interval=5)
    assert clock2.sleeps == 0


def test_bump_without_a_store_takes_the_lowest_store_id_in_the_file(tmp_path: Path) -> None:
    """The rehearsal names no store, so no store id is written into it."""
    path = write_day(tmp_path)
    figures.bump_store_net_sales(tmp_path, "2026-01-02", None, "1.00")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[1] == "2026-01-02,1,112240.59,111016.28,2779,12305.0,0.1108"
    assert lines[2] == ROWS[1]
