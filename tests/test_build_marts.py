"""The dbt build runs under the ETL's grocery run lock. Each mart picks
the dates to rebuild from its own max(load_id), read at a different
moment, so a load that commits during a build can move a mart's
watermark past a date it never selected. Every ETL load holds the run
lock for its whole run; holding the same lock across the build means a
load waits for the build (or stops as busy), and the build waits for a
load that is still running."""

from __future__ import annotations

import subprocess
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import daily_job
import pytest


class FakeLock:
    """The run lock as a second session sees it: busy for the first
    ``busy`` tries, then free. Records what happened, in order."""

    def __init__(self, events: list[str], busy: int = 0, unlock_fails: bool = False) -> None:
        self.events = events
        self.busy = busy
        self.unlock_fails = unlock_fails

    def try_lock(self) -> bool:
        if self.busy:
            self.busy -= 1
            self.events.append("busy")
            return False
        self.events.append("locked")
        return True

    def unlock(self) -> None:
        if self.unlock_fails:  # the idle session was dropped during the build
            self.events.append("unlock failed")
            raise daily_job.JobError("run lock query failed (OperationalError)")
        self.events.append("unlocked")

    def close(self) -> None:
        self.events.append("closed")


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, sleeps: list[float]) -> list[str]:
    happened: list[str] = []
    monkeypatch.setattr(daily_job, "_run_lock_key", lambda: 0x4B535255)
    return happened


def use(
    monkeypatch: pytest.MonkeyPatch, lock: FakeLock, dbt_exit: int = 0,
    load_ids: tuple[int | None, ...] = (41,),
) -> None:
    """``load_ids`` are the newest landing load ids the job reads, in order;
    the last one repeats."""
    def session(key: int):
        assert key == 0x4B535255
        return lock

    def dbt(python: str) -> int:
        lock.events.append(f"dbt build with {python}")
        return dbt_exit

    reads = list(load_ids)

    def newest_load_id() -> int | None:
        value = reads.pop(0) if len(reads) > 1 else reads[0]
        lock.events.append(f"newest load id {value}")
        return value

    monkeypatch.setattr(daily_job, "_run_lock_session", session)
    monkeypatch.setattr(daily_job, "_dbt_build", dbt)
    monkeypatch.setattr(daily_job, "_newest_load_id", newest_load_id)
    monkeypatch.setattr(daily_job, "_record_dbt_results", record)


# The real recorder call, kept before any test replaces it.
_real_record = daily_job._record_dbt_results

# What build-marts asked the recorder to record: (load id, dbt start), in order.
RECORDED: list[tuple[int | None, object]] = []


def record(load_id: int | None, started_at: object) -> bool:
    RECORDED.append((load_id, started_at))
    return True


@pytest.fixture(autouse=True)
def _clear_recorded() -> None:
    RECORDED.clear()


def build() -> int:
    return daily_job.main(["build-marts", "--dbt-python", "/venv-dbt/bin/python"])


def test_the_build_runs_while_the_run_lock_is_held(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events))
    assert build() == 0
    assert events == [
        "locked", "newest load id 41", "dbt build with /venv-dbt/bin/python",
        "unlocked", "closed",
    ]
    assert sleeps == []


def test_the_build_waits_for_a_load_that_holds_the_lock(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events, busy=2))
    assert build() == 0
    assert events[:3] == ["busy", "busy", "locked"]
    assert sleeps == [daily_job.BUILD_LOCK_POLL_SECONDS] * 2


def test_a_lock_held_past_the_wait_fails_without_building(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, FakeLock(events, busy=10_000))
    assert build() == daily_job.EXIT_FAILED
    assert not any(e.startswith("dbt") for e in events)
    assert events[-1] == "closed" and "unlocked" not in events
    assert sum(sleeps) == daily_job.BUILD_LOCK_WAIT_SECONDS
    assert "held the grocery run lock" in capsys.readouterr().err


def test_a_failed_build_still_releases_the_lock(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, FakeLock(events), dbt_exit=1)
    assert build() == daily_job.EXIT_FAILED
    assert events[-2:] == ["unlocked", "closed"]
    assert "dbt build exited 1" in capsys.readouterr().err


def test_the_key_is_the_etl_loaders_own(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("src.grocery_load")
    module.RUN_LOCK_KEY = 1234  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "src.grocery_load", module)
    monkeypatch.setattr(daily_job, "ETL_DIR", Path("/nowhere"))
    assert daily_job._run_lock_key() == 1234


def test_a_dbt_interpreter_that_does_not_exist_is_a_job_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "warehouse").mkdir()
    monkeypatch.setattr(daily_job, "ETL_DIR", tmp_path)
    with pytest.raises(daily_job.JobError, match="could not start /no/such/python"):
        daily_job._dbt_build("/no/such/python")


def test_a_failed_unlock_after_a_successful_build_is_only_a_warning(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The marts are built. If the lock's session was dropped meanwhile,
    the server has already released the lock, and closing the session
    releases it in any case, so the job must not fail."""
    use(monkeypatch, FakeLock(events, unlock_fails=True))
    assert build() == 0
    assert events[-3:] == ["unlock failed", "newest load id 41", "closed"]
    err = capsys.readouterr().err
    assert "warning" in err and "run lock query failed (OperationalError)" in err


def test_a_load_that_committed_after_the_lock_was_lost_fails_the_build(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The lock's session was dropped during the build, so the server let
    the lock go, and a load committed meanwhile: a mart may have read the
    landing tables before that load and another after it. The step must
    fail so the marts are built again, not served as current."""
    use(monkeypatch, FakeLock(events, unlock_fails=True), load_ids=(41, 42))
    assert build() == daily_job.EXIT_FAILED
    assert events[-3:] == ["unlock failed", "newest load id 42", "closed"]
    err = capsys.readouterr().err
    assert "load 42 committed during the build" in err


def test_a_held_lock_does_not_read_the_load_id_again(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the lock held, no load could commit, so the newest load id
    is read once, before the build."""
    use(monkeypatch, FakeLock(events), load_ids=(41, 42))
    assert build() == 0
    assert events.count("newest load id 41") == 1 and "newest load id 42" not in events


def test_the_newest_load_id_reads_every_landing_table(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def query(sql: str, params: dict | None = None) -> list[dict]:
        seen.append(sql)
        return [{"load_id": 7}]

    monkeypatch.setattr(daily_job, "_query", query)
    assert daily_job._newest_load_id() == 7
    for table in ("store_daily_metrics", "department_daily_metrics", "anomaly_flags",
                  "promotions"):
        assert f"grocery.{table}" in seen[0]


def test_a_failed_unlock_after_a_failed_build_keeps_the_builds_error(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(monkeypatch, FakeLock(events, unlock_fails=True), dbt_exit=1)
    assert build() == daily_job.EXIT_FAILED
    assert events[-1] == "closed"
    assert "dbt build exited 1" in capsys.readouterr().err


def test_the_lock_session_notices_a_dropped_connection_within_two_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lock's session sits idle for the whole dbt build. libpq's TCP
    keepalives keep a quiet connection from being dropped along the way
    and make a dead one fail within idle + interval * count seconds,
    instead of after the system default of two hours or more."""
    made: list[tuple[str, dict]] = []

    def create_engine(url: str, **kwargs: object) -> object:
        made.append((url, kwargs))
        return object()

    sqlalchemy = types.ModuleType("sqlalchemy")
    sqlalchemy.create_engine = create_engine  # type: ignore[attr-defined]
    db = types.ModuleType("src.db")
    db.database_url_from_env = lambda: "postgresql+psycopg2://h/db"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sqlalchemy", sqlalchemy)
    monkeypatch.setitem(sys.modules, "src.db", db)
    monkeypatch.setattr(daily_job, "ETL_DIR", Path("/nowhere"))

    daily_job._RunLock(1234)

    assert len(made) == 1
    args = made[0][1]["connect_args"]
    assert args["keepalives"] == 1
    assert args["keepalives_idle"] + args["keepalives_interval"] * args["keepalives_count"] <= 120



def test_dbt_gets_extra_vars_only_when_ks_dbt_vars_is_set(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    # The compose stack's short knot-shore mode loads a few weeks, not the
    # whole years the warehouse's published totals cover, so it replaces
    # those totals with this setting. The workflow never sets it.
    import subprocess

    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(daily_job.subprocess, "run", run)
    monkeypatch.delenv(daily_job.DBT_VARS_ENV, raising=False)
    assert daily_job._dbt_build("/opt/dbt/bin/python") == 0
    monkeypatch.setenv(daily_job.DBT_VARS_ENV, '{"expected_net_sales_by_chain": {}}')
    assert daily_job._dbt_build("/opt/dbt/bin/python") == 0
    assert calls == [
        ["/opt/dbt/bin/python", "run_dbt.py", "build"],
        ["/opt/dbt/bin/python", "run_dbt.py", "build",
         "--vars", '{"expected_net_sales_by_chain": {}}'],
    ]


# --- recording the build's results -----------------------------------------


def test_a_build_is_recorded_after_the_lock_is_released(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events))
    assert build() == 0
    [(load_id, started_at)] = RECORDED
    assert load_id == 41
    assert isinstance(started_at, datetime) and started_at.tzinfo is not None


def test_a_build_a_test_failed_is_recorded_too_and_still_fails(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events), dbt_exit=1)
    assert build() == daily_job.EXIT_FAILED
    assert [r[0] for r in RECORDED] == [41]


def test_nothing_is_recorded_when_dbt_never_ran(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events, busy=10_000))
    assert build() == daily_job.EXIT_FAILED
    assert RECORDED == []


@pytest.mark.parametrize("dbt_exit", [0, 1])
def test_a_recorder_that_fails_changes_nothing_but_a_warning(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], dbt_exit: int,
) -> None:
    use(monkeypatch, FakeLock(events), dbt_exit=dbt_exit)
    monkeypatch.setattr(daily_job, "_record_dbt_results", _real_record)

    def recorder(command, **kwargs):
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(daily_job.subprocess, "run", recorder)
    expected = 0 if dbt_exit == 0 else daily_job.EXIT_FAILED
    assert build() == expected
    warning = "::warning title=dbt results not recorded::the recorder exited 1"
    assert warning in capsys.readouterr().out


def test_the_recorder_is_the_etls_command_on_dbts_own_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[list[str], dict]] = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(daily_job, "ETL_DIR", tmp_path)
    monkeypatch.setattr(daily_job.subprocess, "run", run)
    started = datetime(2026, 12, 19, 10, 7, tzinfo=timezone.utc)
    assert _real_record(47, started) is True
    [(command, kwargs)] = calls
    target = tmp_path / "warehouse" / "target"
    assert command[1:] == [
        "-m", "src.dbt_results", "record",
        "--results", str(target / "run_results.json"),
        "--manifest", str(target / "manifest.json"),
        "--not-before", "2026-12-19T10:07:00+00:00",
        "--load-id", "47",
    ]
    assert kwargs["cwd"] == tmp_path and kwargs["check"] is False
    assert kwargs["timeout"] == daily_job.DBT_RECORD_TIMEOUT_SECONDS
    assert "recorded the build's results" in capsys.readouterr().out

    calls.clear()
    assert _real_record(None, started) is True
    assert "--load-id" not in calls[0][0]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (subprocess.TimeoutExpired(["x"], 60), "ran past 60 s"),
        (FileNotFoundError("no python"), "could not start the recorder (FileNotFoundError)"),
    ],
)
def test_a_recorder_that_hangs_or_cannot_start_only_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    error: Exception, reason: str,
) -> None:
    def run(command, **kwargs):
        raise error

    monkeypatch.setattr(daily_job, "ETL_DIR", tmp_path)
    monkeypatch.setattr(daily_job.subprocess, "run", run)
    assert _real_record(1, datetime.now(timezone.utc)) is False
    out = capsys.readouterr().out
    assert "::warning title=dbt results not recorded::" in out and reason in out
