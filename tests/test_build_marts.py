"""The dbt build runs under the ETL's grocery run lock. Each mart picks
the dates to rebuild from its own max(load_id), read at a different
moment, so a load that commits during a build can move a mart's
watermark past a date it never selected. Every ETL load holds the run
lock for its whole run; holding the same lock across the build means a
load waits for the build (or stops as busy), and the build waits for a
load that is still running."""

from __future__ import annotations

import sys
import types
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
