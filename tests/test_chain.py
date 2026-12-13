"""The chain the job generates and loads comes from one setting,
KS_CHAIN. The sim is told the chain on every command; the ETL reads it
from the sim's manifest and picks that chain's detection rules itself, so
the job never passes a rules file. Before anything is generated, the job
compares KS_CHAIN with the chain the database holds and stops, naming
both, when they differ: two chains' store ids overlap, so their rows
would mix in one history."""

from __future__ import annotations

import argparse
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import daily_job
import pytest


@pytest.fixture(autouse=True)
def no_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv(daily_job.CHAIN_ENV, raising=False)
    monkeypatch.delenv(daily_job.TRIGGER_ENV, raising=False)


class FakeSim:
    """subprocess.run in place of the sim: records each command and writes
    the date folders a ``backfill --start-date D --days N`` writes (D and
    the N - 1 days after it)."""

    def __init__(self, chain_id: str = "rural-edge") -> None:
        self.commands: list[list[str]] = []
        # The id the sim's loader reads from a chain folder's chain.yaml.
        self.chain_id = chain_id

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[1] == "-c" and "load_chain" in argv[2]:  # a chain folder's id
            return subprocess.CompletedProcess(argv, 0, self.chain_id + "\n")
        if argv[1] == "-c":  # the calendar probe
            return subprocess.CompletedProcess(argv, 0, "2030-12-31\n")
        cli = argv[3:]
        self.commands.append(cli)
        if cli[0] == "backfill":
            out = Path(cli[cli.index("--output") + 1])
            first = date.fromisoformat(cli[cli.index("--start-date") + 1])
            for n in range(int(cli[cli.index("--days") + 1])):
                day = date.fromordinal(first.toordinal() + n)
                folder = out / "daily" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "store_summary.csv").write_text("x\n")
        return subprocess.CompletedProcess(argv, 0, "")


def generate(tmp_path: Path, chain: str | None = None, start: str = "2026-04-12",
             end: str = "2026-04-14") -> argparse.Namespace:
    argv = ["generate", "--start", start, "--end", end, "--output", str(tmp_path / "sim")]
    if chain:
        argv += ["--chain", chain]
    return daily_job.build_parser().parse_args(argv)


def test_every_sim_command_names_the_chain_from_ks_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    assert daily_job.cmd_generate(generate(tmp_path)) == 0
    assert [c[0] for c in sim.commands] == ["init", "backfill"]
    for command in sim.commands:
        assert command[command.index("--chain") + 1] == "knot-shore"
        # The chain file holds the seed; the job does not pass another.
        assert "--seed" not in command


@pytest.mark.parametrize(("start", "end", "days"), [
    ("2026-04-14", "2026-04-14", "1"),
    # The knot-shore history the cut-over built: 1,073 dates, which the
    # job used to generate with 154 sim processes.
    ("2024-01-01", "2026-12-08", "1073"),
])
def test_the_whole_range_is_generated_by_one_sim_process(
    start: str, end: str, days: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    assert daily_job.cmd_generate(generate(tmp_path, start=start, end=end)) == 0
    assert [c[0] for c in sim.commands] == ["init", "backfill"]
    backfill = sim.commands[1]
    assert backfill[backfill.index("--start-date") + 1] == start
    assert backfill[backfill.index("--days") + 1] == days


def test_without_dates_only_the_store_dimension_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A run with nothing to load: the sim's init alone writes the chain's
    # stores, from which the ETL refreshes grocery.dim_stores.
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    args = daily_job.build_parser().parse_args(["generate", "--output", str(tmp_path / "sim")])
    assert daily_job.cmd_generate(args) == 0
    assert [c[0] for c in sim.commands] == ["init"]
    assert sim.commands[0][sim.commands[0].index("--chain") + 1] == "knot-shore"


def test_a_start_without_an_end_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    args = daily_job.build_parser().parse_args(
        ["generate", "--start", "2026-04-12", "--output", str(tmp_path / "sim")])
    with pytest.raises(daily_job.JobError, match="both start and end, or neither"):
        daily_job.cmd_generate(args)
    assert sim.commands == []


def test_the_chain_option_wins_over_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    assert daily_job.cmd_generate(generate(tmp_path, "reference-8")) == 0
    assert all(c[c.index("--chain") + 1] == "reference-8" for c in sim.commands)


def test_without_a_chain_nothing_is_generated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    with pytest.raises(daily_job.JobError, match="KS_CHAIN is not set"):
        daily_job.cmd_generate(generate(tmp_path))
    assert sim.commands == []


@pytest.mark.parametrize("bad", ["Knot-Shore", "-x", "a b", "knot-shore\nx=1"])
def test_a_chain_that_is_not_a_chain_id_is_refused(
    bad: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daily_job.subprocess, "run", FakeSim())
    monkeypatch.setenv(daily_job.CHAIN_ENV, bad)
    with pytest.raises(daily_job.JobError, match="not a chain id"):
        daily_job.cmd_generate(generate(tmp_path))


# A chain the repositories do not ship: a folder holding chain.yaml (and,
# for a chain with a trade-area profile of its own, detection_rules.yaml),
# given to KS_CHAIN by its path.


def chain_folder(tmp_path: Path, rules: bool = True) -> Path:
    folder = tmp_path / "chains" / "rural-edge"
    folder.mkdir(parents=True)
    (folder / "chain.yaml").write_text("chain_id: rural-edge\n", encoding="utf-8")
    if rules:
        (folder / "detection_rules.yaml").write_text("rules: {}\n", encoding="utf-8")
    return folder


def test_a_chain_folder_is_given_to_the_sim_by_its_full_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = chain_folder(tmp_path)
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "chains/rural-edge")
    assert daily_job.cmd_generate(generate(tmp_path)) == 0
    assert [c[0] for c in sim.commands] == ["init", "backfill"]
    for command in sim.commands:
        assert command[command.index("--chain") + 1] == str(folder.resolve())


@pytest.mark.parametrize("bad", ["../chains/x", "./missing", "chains/rural-edge/chain.yaml"])
def test_a_path_that_is_not_a_chain_folder_is_refused(
    bad: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain_folder(tmp_path)
    sim = FakeSim()
    monkeypatch.setattr(daily_job.subprocess, "run", sim)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(daily_job.CHAIN_ENV, bad)
    with pytest.raises(daily_job.JobError, match="not a folder holding chain.yaml"):
        daily_job.cmd_generate(generate(tmp_path))
    assert sim.commands == []


def test_a_chain_path_with_a_control_character_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The chain is written to $GITHUB_OUTPUT as key=value lines, and a
    # line break would add a key of its own.
    monkeypatch.setattr(daily_job.subprocess, "run", FakeSim())
    monkeypatch.setenv(daily_job.CHAIN_ENV, str(chain_folder(tmp_path)) + "\nchain_id=x")
    with pytest.raises(daily_job.JobError, match="control character"):
        daily_job.cmd_generate(generate(tmp_path))


def test_a_chain_folder_whose_id_breaks_the_rule_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daily_job.subprocess, "run", FakeSim(chain_id="Rural Edge"))
    monkeypatch.setenv(daily_job.CHAIN_ENV, str(chain_folder(tmp_path)))
    recorded(monkeypatch, None, rows=False)
    with pytest.raises(daily_job.JobError, match="not a chain id"):
        daily_job.cmd_chain_check(daily_job.build_parser().parse_args(["chain-check"]))


def test_chain_check_compares_the_id_in_a_chain_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(daily_job.subprocess, "run", FakeSim())
    monkeypatch.setenv(daily_job.CHAIN_ENV, str(chain_folder(tmp_path)))
    recorded(monkeypatch, "rural-edge", rows=True)
    args = daily_job.build_parser().parse_args(["chain-check"])
    assert daily_job.cmd_chain_check(args) == 0
    assert "chain_id=rural-edge" in out.read_text().splitlines()
    recorded(monkeypatch, "knot-shore", rows=True)
    with pytest.raises(daily_job.JobError, match="holds the knot-shore chain"):
        daily_job.cmd_chain_check(args)


class FakeEtl:
    def __init__(self) -> None:
        self.runs: list[tuple[str, ...]] = []

    def __call__(self, *args: str, env: dict[str, str] | None = None
                 ) -> subprocess.CompletedProcess[str]:
        self.runs.append(args)
        return subprocess.CompletedProcess(list(args), 0, "")


@pytest.mark.parametrize("argv", [
    ["load", "--output", "/tmp/sim", "--through", "2026-04-14"],
    ["replace", "--output", "/tmp/sim", "--start", "2024-01-01", "--end", "2026-04-14"],
])
def test_the_etl_picks_the_chains_rules_from_the_manifest(
    argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    etl = FakeEtl()
    monkeypatch.setattr(daily_job, "_etl", etl)
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    args = daily_job.build_parser().parse_args(argv)
    assert daily_job.COMMANDS[args.command](args) == 0
    assert etl.runs and all("--rules-path" not in run for run in etl.runs)


@pytest.mark.parametrize("command", ["load", "replace"])
def test_a_chain_folder_hands_the_etl_its_own_rules_file(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = chain_folder(tmp_path)
    etl = FakeEtl()
    monkeypatch.setattr(daily_job, "_etl", etl)
    monkeypatch.setenv(daily_job.CHAIN_ENV, str(folder))
    dates = (["--through", "2026-04-14"] if command == "load"
             else ["--start", "2026-04-12", "--end", "2026-04-14"])
    args = daily_job.build_parser().parse_args([command, "--output", "/tmp/sim", *dates])
    assert daily_job.COMMANDS[command](args) == 0
    load = etl.runs[-1]
    assert load[load.index("--rules-path") + 1] == str(folder.resolve() / "detection_rules.yaml")


def test_a_chain_folder_without_a_rules_file_leaves_the_choice_to_the_etl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    etl = FakeEtl()
    monkeypatch.setattr(daily_job, "_etl", etl)
    monkeypatch.setenv(daily_job.CHAIN_ENV, str(chain_folder(tmp_path, rules=False)))
    args = daily_job.build_parser().parse_args(
        ["load", "--output", "/tmp/sim", "--through", "2026-04-14"])
    assert daily_job.cmd_load(args) == 0
    assert all("--rules-path" not in run for run in etl.runs)


# chain_problem(wanted, recorded, has_rows): the rule behind chain-check.


def test_an_empty_database_takes_any_chain() -> None:
    assert daily_job.chain_problem("knot-shore", None, has_rows=False) is None


def test_the_chain_the_database_recorded_is_accepted() -> None:
    assert daily_job.chain_problem("knot-shore", "knot-shore", has_rows=True) is None


def test_another_recorded_chain_is_refused_naming_both() -> None:
    problem = daily_job.chain_problem("knot-shore", "reference-8", has_rows=True)
    assert problem is not None
    assert "holds the reference-8 chain" in problem and "KS_CHAIN is knot-shore" in problem


def test_history_from_before_runs_recorded_a_chain_is_the_reference_chain() -> None:
    # Every load before ops.pipeline_runs.chain_id existed was reference-8;
    # the ETL reads such a history the same way.
    assert daily_job.chain_problem("reference-8", None, has_rows=True) is None
    problem = daily_job.chain_problem("knot-shore", None, has_rows=True)
    assert problem is not None
    assert "before runs recorded their chain" in problem
    assert "reference-8" in problem


def recorded(monkeypatch: pytest.MonkeyPatch, chain: str | None, rows: bool,
             column: bool = True) -> list[str]:
    """Stand-in database: the chain column (or not), the latest successful
    run that named a chain, and whether the landing tables have rows."""
    seen: list[str] = []

    def query(sql: str, params: dict[str, object] | None = None, *,
              write: bool = False) -> list[dict[str, object]]:
        seen.append(sql)
        if "information_schema.columns" in sql:
            return [{"present": 1}] if column else []
        if "ops.pipeline_runs" in sql:
            return [{"chain_id": chain, "run_id": 7, "status": "succeeded",
                     "business_date_from": None}] if chain else []
        if "grocery.store_daily_metrics" in sql:
            return [{"has_rows": rows}]
        raise AssertionError(sql)

    monkeypatch.setattr(daily_job, "_query", query)
    return seen


def test_chain_check_passes_and_reports_both_chains(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    recorded(monkeypatch, "knot-shore", rows=True)
    args = daily_job.build_parser().parse_args(["chain-check"])
    assert daily_job.cmd_chain_check(args) == 0
    assert "knot-shore" in capsys.readouterr().out
    lines = out.read_text().splitlines()
    assert "chain_id=knot-shore" in lines and "database_chain=knot-shore" in lines


def test_chain_check_stops_on_a_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    recorded(monkeypatch, "reference-8", rows=True)
    args = daily_job.build_parser().parse_args(["chain-check"])
    with pytest.raises(daily_job.JobError, match="holds the reference-8 chain"):
        daily_job.cmd_chain_check(args)


def test_chain_check_reads_a_database_before_the_chain_column(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(daily_job.CHAIN_ENV, "knot-shore")
    seen = recorded(monkeypatch, None, rows=True, column=False)
    args = daily_job.build_parser().parse_args(["chain-check"])
    with pytest.raises(daily_job.JobError, match="before runs recorded their chain"):
        daily_job.cmd_chain_check(args)
    assert not any("SELECT chain_id" in sql for sql in seen)


def test_status_reports_the_chain_the_database_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    def query(sql: str, params: dict[str, object] | None = None, *,
              write: bool = False) -> list[dict[str, object]]:
        if "max(date)" in sql:
            return [{"d": date(2026, 4, 14)}]
        if "information_schema.columns" in sql:
            return [{"present": 1}]
        if "SELECT chain_id" in sql:
            return [{"chain_id": "knot-shore", "run_id": 9, "status": "succeeded",
                     "business_date_from": None}]
        if "FROM ops.pipeline_runs" in sql:
            return [{"run_id": 9, "status": "succeeded", "macro_status": None,
                     "business_date_from": None, "business_date_to": None, "rows_store": 25,
                     "rows_department": 250, "rows_flags": 1, "started_at": None,
                     "finished_at": None, "trigger": "manual", "chain_id": "knot-shore"}]
        return [{"store": 1, "department": 2, "flags": 3}]

    monkeypatch.setattr(daily_job, "_query", query)
    assert daily_job.cmd_status(daily_job.build_parser().parse_args(["status"])) == 0
    assert "chain_id=knot-shore" in out.read_text().splitlines()


def run_row(run_id: int, chain: str, status: str, loaded: bool) -> dict[str, object]:
    return {"run_id": run_id, "chain_id": chain, "status": status,
            "business_date_from": "2026-12-01" if loaded else None}


def test_a_failed_run_that_committed_dates_names_the_chain() -> None:
    # run-daily keeps the dates it loaded before a failure, so a first load
    # that failed part-way leaves that chain's rows: the ETL counts it, and
    # the job must too, or it would call those rows reference-8.
    runs = [run_row(2, "knot-shore", "failed", loaded=True)]
    assert daily_job.latest_recorded_chain(runs) == ("knot-shore", 2)


def test_a_refused_run_does_not_name_the_chain() -> None:
    # A run refused before loading names the chain it was given but wrote
    # nothing, so the chain of the run before it still holds.
    runs = [run_row(3, "knot-shore", "failed", loaded=False),
            run_row(2, "reference-8", "succeeded", loaded=True)]
    assert daily_job.latest_recorded_chain(runs) == ("reference-8", 2)


def test_a_successful_run_names_the_chain_even_with_nothing_loaded() -> None:
    runs = [run_row(4, "knot-shore", "succeeded", loaded=False),
            run_row(3, "reference-8", "succeeded", loaded=True)]
    assert daily_job.latest_recorded_chain(runs) == ("knot-shore", 4)


def test_no_run_naming_a_chain_names_none() -> None:
    assert daily_job.latest_recorded_chain([]) == (None, None)
    assert daily_job.latest_recorded_chain(
        [run_row(1, "knot-shore", "running", loaded=False)]) == (None, None)
