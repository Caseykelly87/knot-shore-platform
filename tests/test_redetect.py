"""``daily_job.py redetect``: it runs the ETL's redetect over the range,
passes the dry run and the trigger through, reads the ETL's one-line
report among its log lines, and writes the flags per rule before and
after to the job summary and the step outputs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import daily_job
import pytest

REPORT = {
    "start": "2024-01-01",
    "end": "2026-12-31",
    "chain_id": "knot-shore",
    "dates_changed": 128,
    "flags_added": 0,
    "flags_removed": 135,
    "flags_by_rule": {
        "department_coverage": {"before": 510, "after": 510},
        "department_reconciliation": {"before": 671, "after": 536},
    },
    "triage_rows_without_flag": 0,
    "dry_run": True,
}


def etl_answer(report: dict | None, _code: int = 0, *events: dict) -> str:
    lines = [json.dumps({"event": "detection_rules", "chain_id": "knot-shore"})]
    lines += [json.dumps(e) for e in events]
    if report is not None:
        lines.append(json.dumps(report))
    return "\n".join(lines) + "\n"


class FakeEtl:
    """Stands in for ``daily_job._etl``: records each call and answers with
    ``stdout`` and ``code``."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict | None]] = []
        self.stdout = etl_answer(REPORT)
        self.code = 0

    def __call__(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        self.calls.append((args, env))
        return subprocess.CompletedProcess(list(args), self.code, self.stdout, None)


@pytest.fixture
def etl(monkeypatch: pytest.MonkeyPatch) -> FakeEtl:
    fake = FakeEtl()
    monkeypatch.setattr(daily_job, "_etl", fake)
    monkeypatch.delenv("KS_RUN_TRIGGER", raising=False)
    monkeypatch.delenv("KS_CHAIN", raising=False)
    return fake


@pytest.fixture
def github_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    output, summary = tmp_path / "output", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    return output, summary


def redetect(*argv: str) -> int:
    return daily_job.main(["redetect", *argv])


def test_a_dry_run_asks_the_etl_for_a_dry_run_of_the_range(
    etl: FakeEtl, github_files: tuple[Path, Path],
) -> None:
    assert redetect("--start", "2024-01-01", "--end", "2026-12-31", "--dry-run",
                    "--trigger", "manual") == 0
    (args, env), = etl.calls
    assert args == ("src.grocery_cli", "redetect", "--start", "2024-01-01",
                    "--end", "2026-12-31", "--dry-run", "--trigger", "manual")
    assert env is not None and env["KS_RUN_TRIGGER"] == "manual"


def test_a_kept_run_passes_no_dry_run_flag(etl: FakeEtl, github_files: tuple[Path, Path]) -> None:
    etl.stdout = etl_answer({**REPORT, "dry_run": False})
    assert redetect("--start", "2024-01-01", "--end", "2026-12-31") == 0
    (args, _), = etl.calls
    assert "--dry-run" not in args
    output, summary = github_files
    assert "dry_run=false\n" in output.read_text()
    assert "The change is kept." in summary.read_text()


def test_the_report_goes_to_the_outputs_and_the_summary(
    etl: FakeEtl, github_files: tuple[Path, Path],
) -> None:
    assert redetect("--start", "2024-01-01", "--end", "2026-12-31", "--dry-run") == 0
    output, summary = github_files
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values == {
        "dry_run": "true", "dates_changed": "128", "flags_added": "0",
        "flags_removed": "135", "flags_before": "1181", "flags_after": "1046",
        "triage_rows_without_flag": "0",
    }
    text = summary.read_text()
    assert "### Redetect 2024-01-01 to 2026-12-31 (dry run: nothing was kept)" in text
    assert "| `department_reconciliation` | 671 | 536 | -135 |" in text
    assert "| `department_coverage` | 510 | 510 | +0 |" in text
    assert "| **All rules** | **1,181** | **1,046** | **-135** |" in text
    assert "Triage rows in the range left without their flag: 0." in text
    assert "The change is kept." not in text


def test_a_database_without_triage_is_said_so() -> None:
    text = daily_job.redetect_summary({**REPORT, "triage_rows_without_flag": None})
    assert "The database has no triage schema." in text


def test_an_end_before_the_start_is_refused_before_the_etl_runs(etl: FakeEtl) -> None:
    assert redetect("--start", "2026-12-02", "--end", "2026-12-01") == daily_job.EXIT_FAILED
    assert etl.calls == []


def test_a_held_run_lock_is_busy_and_changes_nothing(
    etl: FakeEtl, github_files: tuple[Path, Path],
) -> None:
    etl.stdout, etl.code = etl_answer(None, 1, {"event": "run_in_progress"}), 1
    assert redetect("--start", "2024-01-01", "--end", "2024-01-02") == daily_job.EXIT_BUSY
    assert not github_files[1].exists()


def test_a_failed_redetect_fails_the_step(etl: FakeEtl, github_files: tuple[Path, Path]) -> None:
    etl.stdout, etl.code = etl_answer(None, 1, {"event": "redetect_failed"}), 1
    assert redetect("--start", "2024-01-01", "--end", "2024-01-02") == daily_job.EXIT_FAILED


def test_no_report_fails_the_step(etl: FakeEtl, github_files: tuple[Path, Path]) -> None:
    etl.stdout = etl_answer(None)
    assert redetect("--start", "2024-01-01", "--end", "2024-01-02") == daily_job.EXIT_FAILED
