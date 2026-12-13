"""Every run records what started it: GitHub's own schedule, a dispatch
from Cloud Scheduler, or someone running the workflow by hand. The
workflow works the name out once, the load hands it to the ETL's
run-daily (as KS_RUN_TRIGGER, and as --trigger where run-daily accepts
it), and a run the job records as failed before any load carries it too."""

from __future__ import annotations

import argparse
import subprocess
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import daily_job
import pytest


@pytest.mark.parametrize(
    ("event", "requested", "trigger"),
    [
        ("schedule", "", "github-schedule"),
        ("schedule", "cloud-scheduler", "github-schedule"),
        ("workflow_dispatch", "", "manual"),
        ("workflow_dispatch", "manual", "manual"),
        ("workflow_dispatch", "cloud-scheduler", "cloud-scheduler"),
        ("workflow_dispatch", " cloud-scheduler ", "cloud-scheduler"),
    ],
)
def test_the_trigger_comes_from_the_event_and_the_dispatch_input(
    event: str, requested: str, trigger: str
) -> None:
    assert daily_job.run_trigger(event, requested) == trigger


@pytest.mark.parametrize(
    ("event", "requested"),
    [("workflow_dispatch", "github-schedule"), ("workflow_dispatch", "nightly"),
     ("push", ""), ("", "")],
)
def test_an_unknown_trigger_is_refused_before_anything_runs(event: str, requested: str) -> None:
    with pytest.raises(daily_job.JobError, match="manual, cloud-scheduler"):
        daily_job.run_trigger(event, requested)


def test_the_trigger_command_writes_the_name_as_a_step_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert daily_job.main(["trigger", "--event", "workflow_dispatch",
                           "--requested", "cloud-scheduler"]) == 0
    assert out.read_text(encoding="utf-8") == "trigger=cloud-scheduler\n"
    assert "cloud-scheduler" in capsys.readouterr().out


class FakeEtl:
    """Records each ETL command and its environment; answers run-daily
    --help with or without a --trigger option."""

    def __init__(self, accepts_trigger: bool) -> None:
        self.accepts_trigger = accepts_trigger
        self.runs: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def __call__(self, *args: str, env: dict[str, str] | None = None
                 ) -> subprocess.CompletedProcess[str]:
        self.runs.append((args, env))
        if "--help" in args:
            text = "--sim-output-root --through --with-macro"
            text += " --trigger TRIGGER" if self.accepts_trigger else ""
            return subprocess.CompletedProcess(list(args), 0, text)
        return subprocess.CompletedProcess(list(args), 0, "")

    def loads(self) -> list[tuple[tuple[str, ...], dict[str, str] | None]]:
        return [r for r in self.runs if "--help" not in r[0]]


def load_args(trigger: str | None) -> argparse.Namespace:
    return argparse.Namespace(output=Path("/tmp/sim-output"), through=date(2026, 1, 3),
                              with_macro=True, trigger=trigger)


@pytest.fixture
def no_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv(daily_job.TRIGGER_ENV, raising=False)


def test_run_daily_gets_the_trigger_as_argument_and_environment_when_it_accepts_it(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    etl = FakeEtl(accepts_trigger=True)
    monkeypatch.setattr(daily_job, "_etl", etl)
    assert daily_job.cmd_load(load_args("cloud-scheduler")) == 0
    [(args, env)] = etl.loads()
    assert args[:2] == ("src.grocery_cli", "run-daily")
    assert args[-2:] == ("--trigger", "cloud-scheduler")
    assert env is not None and env[daily_job.TRIGGER_ENV] == "cloud-scheduler"


def test_an_etl_without_the_option_still_gets_the_environment_variable(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    etl = FakeEtl(accepts_trigger=False)
    monkeypatch.setattr(daily_job, "_etl", etl)
    assert daily_job.cmd_load(load_args("github-schedule")) == 0
    [(args, env)] = etl.loads()
    assert "--trigger" not in args
    assert env is not None and env[daily_job.TRIGGER_ENV] == "github-schedule"


def test_the_trigger_can_come_from_the_environment_alone(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    monkeypatch.setenv(daily_job.TRIGGER_ENV, "manual")
    etl = FakeEtl(accepts_trigger=True)
    monkeypatch.setattr(daily_job, "_etl", etl)
    args = daily_job.build_parser().parse_args(
        ["replace", "--output", "/tmp/x", "--start", "2026-01-01", "--end", "2026-01-02"])
    assert daily_job.cmd_replace(args) == 0
    [(called, env)] = etl.loads()
    assert called[:2] == ("src.grocery_cli", "backfill")
    assert called[-2:] == ("--trigger", "manual")
    assert env is not None and env[daily_job.TRIGGER_ENV] == "manual"


def test_without_a_trigger_nothing_is_added(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    etl = FakeEtl(accepts_trigger=True)
    monkeypatch.setattr(daily_job, "_etl", etl)
    assert daily_job.cmd_load(load_args(None)) == 0
    assert etl.runs and all("--help" not in r[0] for r in etl.runs)
    [(args, env)] = etl.loads()
    assert "--trigger" not in args and env is None


def test_a_trigger_name_must_be_a_short_lowercase_word() -> None:
    parser = daily_job.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["load", "--output", "/tmp/x", "--through", "2026-01-03",
                           "--trigger", "Cloud Scheduler; rm"])


Query = Callable[..., list[dict[str, Any]]]


def recording_query(has_column: bool, sqls: list[str]) -> Query:
    def query(sql: str, params: dict[str, object] | None = None, *, write: bool = False
              ) -> list[dict[str, Any]]:
        sqls.append(sql)
        if "information_schema.columns" in sql:
            return [{"present": 1}] if has_column else []
        if sql.startswith("INSERT"):
            assert params is not None
            return [{"run_id": 7}]
        return []
    return query


@pytest.mark.parametrize("has_column", [True, False])
def test_a_failure_before_any_load_records_the_trigger_where_the_column_exists(
    has_column: bool, monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    sqls: list[str] = []
    monkeypatch.setattr(daily_job, "_query", recording_query(has_column, sqls))
    args = daily_job.build_parser().parse_args(
        ["mark-failed", "--reason", "daily job failed", "--trigger", "cloud-scheduler"])
    assert daily_job.cmd_mark_failed(args) == 0
    [insert] = [s for s in sqls if s.startswith("INSERT")]
    assert ("trigger" in insert) is has_column


def test_status_reports_the_trigger_the_run_row_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    def query(sql: str, params: dict[str, object] | None = None, *, write: bool = False
              ) -> list[dict[str, Any]]:
        if "information_schema.columns" in sql:
            return [{"present": 1}]
        if "max(date)" in sql:
            return [{"d": date(2026, 1, 3)}]
        if "SELECT chain_id" in sql:
            return []
        if "FROM ops.pipeline_runs" in sql:
            assert "trigger" in sql
            return [{"run_id": 9, "status": "succeeded", "macro_status": "succeeded",
                     "trigger": "cloud-scheduler", "rows_store": 8, "rows_department": 80,
                     "rows_flags": 1}]
        return [{"store": 1, "department": 2, "flags": 3}]

    monkeypatch.setattr(daily_job, "_query", query)
    assert daily_job.cmd_status(daily_job.build_parser().parse_args(["status"])) == 0
    assert "run_trigger=cloud-scheduler\n" in out.read_text(encoding="utf-8")
    assert '"trigger": "cloud-scheduler"' in capsys.readouterr().out


def status_rows(sqls: list[tuple[str, dict[str, object] | None]]) -> Query:
    """ops.pipeline_runs holds run 9, this job's, and run 10, started from
    a laptop after this job's load."""
    rows = {9: {"run_id": 9, "status": "succeeded", "macro_status": "succeeded",
                "trigger": "cloud-scheduler", "rows_store": 8, "rows_department": 80,
                "rows_flags": 1},
            10: {"run_id": 10, "status": "failed", "macro_status": None,
                 "trigger": "manual", "rows_store": 0, "rows_department": 0,
                 "rows_flags": 0}}

    def query(sql: str, params: dict[str, object] | None = None, *, write: bool = False
              ) -> list[dict[str, Any]]:
        if "information_schema.columns" in sql:
            return [{"present": 1}]
        if "max(date)" in sql:
            return [{"d": date(2026, 1, 3)}]
        if "SELECT chain_id" in sql:
            return []
        if "FROM ops.pipeline_runs" in sql:
            sqls.append((sql, params))
            ids = (params or {}).get("ids")
            wanted = sorted(rows) if ids is None else sorted(set(rows) & set(ids))  # type: ignore[call-overload]
            return [rows[wanted[-1]]] if wanted else []
        return [{"store": 1, "department": 2, "flags": 3}]
    return query


def test_status_reports_this_jobs_run_not_a_newer_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    sqls: list[tuple[str, dict[str, object] | None]] = []
    monkeypatch.setattr(daily_job, "_query", status_rows(sqls))
    args = daily_job.build_parser().parse_args(["status", "--run-ids", "8,9"])
    assert daily_job.cmd_status(args) == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert "run_id=9" in lines and "run_status=succeeded" in lines
    assert sqls[0][1] == {"ids": [8, 9]}


def test_status_without_run_ids_reports_the_newest_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run by hand, with no ids, status reports the newest run row."""
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(daily_job, "_query", status_rows([]))
    assert daily_job.cmd_status(daily_job.build_parser().parse_args(["status"])) == 0
    assert "run_id=10" in out.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(("name", "accepted"), [
    ("a" * 32, True), ("a" * 33, False), ("compose_rehearsal", True), ("9am", True),
    ("Cloud", False), ("", False),
])
def test_a_trigger_name_follows_the_etls_rule(name: str, accepted: bool) -> None:
    """The ETL's check on ops.pipeline_runs.trigger is ^[a-z0-9_-]{1,32}$; a
    name the job accepts must not be refused by the load afterwards."""
    argv = ["load", "--output", "/tmp/x", "--through", "2026-01-03", "--trigger", name]
    if accepted:
        assert daily_job.build_parser().parse_args(argv).trigger == name
    else:
        with pytest.raises(SystemExit):
            daily_job.build_parser().parse_args(argv)


def test_a_malformed_trigger_in_the_environment_stops_the_load_before_the_etl(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(daily_job.TRIGGER_ENV, "Cloud Scheduler")
    etl = FakeEtl(accepts_trigger=True)
    monkeypatch.setattr(daily_job, "_etl", etl)
    argv = ["load", "--output", "/tmp/x", "--through", "2026-01-03"]
    assert daily_job.main(argv) == daily_job.EXIT_FAILED
    assert "KS_RUN_TRIGGER" in capsys.readouterr().err
    assert etl.runs == []


def test_a_malformed_trigger_in_the_environment_still_lets_the_failure_be_recorded(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(daily_job.TRIGGER_ENV, "Cloud Scheduler")
    sqls: list[str] = []
    monkeypatch.setattr(daily_job, "_query", recording_query(True, sqls))
    assert daily_job.main(["mark-failed", "--reason", "daily job failed"]) == 0
    [insert] = [s for s in sqls if s.startswith("INSERT")]
    assert "trigger" not in insert
    assert "without a trigger" in capsys.readouterr().err


def test_an_empty_trigger_in_the_environment_means_none(
    monkeypatch: pytest.MonkeyPatch, no_outputs: None
) -> None:
    monkeypatch.setenv(daily_job.TRIGGER_ENV, "  ")
    etl = FakeEtl(accepts_trigger=True)
    monkeypatch.setattr(daily_job, "_etl", etl)
    assert daily_job.cmd_load(load_args(None)) == 0
    [(args, env)] = etl.loads()
    assert "--trigger" not in args and env is None
