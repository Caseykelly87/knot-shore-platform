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

    def __init__(self, events: list[str], busy: int = 0) -> None:
        self.events = events
        self.busy = busy

    def try_lock(self) -> bool:
        if self.busy:
            self.busy -= 1
            self.events.append("busy")
            return False
        self.events.append("locked")
        return True

    def unlock(self) -> None:
        self.events.append("unlocked")

    def close(self) -> None:
        self.events.append("closed")


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, sleeps: list[float]) -> list[str]:
    happened: list[str] = []
    monkeypatch.setattr(daily_job, "_run_lock_key", lambda: 0x4B535255)
    return happened


def use(monkeypatch: pytest.MonkeyPatch, lock: FakeLock, dbt_exit: int = 0) -> None:
    def session(key: int):
        assert key == 0x4B535255
        return lock

    def dbt(python: str) -> int:
        lock.events.append(f"dbt build with {python}")
        return dbt_exit

    monkeypatch.setattr(daily_job, "_run_lock_session", session)
    monkeypatch.setattr(daily_job, "_dbt_build", dbt)


def build() -> int:
    return daily_job.main(["build-marts", "--dbt-python", "/venv-dbt/bin/python"])


def test_the_build_runs_while_the_run_lock_is_held(
    events: list[str], sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, FakeLock(events))
    assert build() == 0
    assert events == ["locked", "dbt build with /venv-dbt/bin/python", "unlocked", "closed"]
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
