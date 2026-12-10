"""A page the portal rendered from its fixtures while the API was slow is
cached for FALLBACK_RETRY_SECONDS (300 s); the first request after that
returns it once more and renders it again. Clearing the data tag instead
would drop every page, which at a few hundred pages costs more renders
than the step has time for. So the job waits out the fallback and reads
only the pages that fell back until they show the database. A page that
shows the database with another date is cached until the next clear, so
that one still needs a re-clear."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

import daily_job
import pytest
from conftest import API, PAGES, CachingPortal, Response, list_answers

PORTAL = "https://portal.example"
THROUGH = "2026-01-03"
RECOVERY_WAIT = daily_job.FALLBACK_RETRY_SECONDS + daily_job.RECOVERY_MARGIN_SECONDS
READ_WAITS = [daily_job.RECOVERY_READ_WAIT_SECONDS] * (daily_job.RECOVERY_READS - 1)


def revalidate() -> int:
    args = argparse.Namespace(portal_url=PORTAL, api_url=API, through=daily_job._iso(THROUGH))
    return daily_job.cmd_revalidate(args)


@pytest.fixture
def outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], dict[str, str]]:
    """Reads back the step outputs the job wrote to $GITHUB_OUTPUT."""
    path = tmp_path / "github_output"
    path.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))

    def read() -> dict[str, str]:
        lines = path.read_text(encoding="utf-8").splitlines()
        return dict(line.partition("=")[::2] for line in lines)

    return read


def stale_once(cached_portal: CachingPortal, monkeypatch: pytest.MonkeyPatch,
               path: str = "/exceptions") -> None:
    """The first render of ``path`` shows the database through the day
    before, as a render cached before this run's data was visible would."""
    first = {"done": False}
    real = cached_portal.__call__

    def answer(method: str, url: str, headers: dict[str, str] | None = None) -> Response:
        status, hdrs, body = real(method, url, headers)
        if url == PORTAL + path and not first["done"]:
            first["done"] = True
            old = body.replace(THROUGH, "2026-01-02")
            cached_portal.cache[path] = (old, None)
            return status, hdrs, old
        return status, hdrs, body

    monkeypatch.setattr(daily_job, "_http", answer)


def test_a_store_page_built_from_the_fixtures_recovers_without_a_reclear(
    cached_portal: CachingPortal, sleeps: list[float], outputs: Callable[[], dict[str, str]]
) -> None:
    # The run of 2026-12-04 22:44 UTC: the first render of /stores/8 fell
    # back to the portal's fixtures; the API answered in time afterwards.
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    assert revalidate() == 0
    assert cached_portal.clears() == 1
    assert cached_portal.render_count["/stores/8"] == 2
    # Only the page that fell back is read again: once to start its new
    # render, once more to see it.
    assert cached_portal.reads("/stores/8") == 3
    assert all(cached_portal.reads(p) == 1 for p in PAGES if p != "/stores/8")
    assert sleeps == [RECOVERY_WAIT, daily_job.RECOVERY_READ_WAIT_SECONDS]
    got = outputs()
    assert (got["revalidate_reclears"], got["revalidate_recovery_rounds"]) == ("0", "1")
    assert got["revalidate_fallback_pages"] == "/stores/8"


def test_at_355_pages_one_fallback_renders_one_page_again(
    cached_portal: CachingPortal, sleeps: list[float]
) -> None:
    # Ten times today's stores: 340 store pages, 10 departments, 5 index pages.
    cached_portal.api = list_answers(store_ids=tuple(range(1, 341)))
    cached_portal.renders["/stores/200"] = ["portal-fixture", "database"]
    assert revalidate() == 0
    assert cached_portal.clears() == 1
    assert sum(cached_portal.render_count.values()) == 355 + 1


def test_the_old_retries_only_read_the_cached_fallback_again(
    cached_portal: CachingPortal, sleeps: list[float]
) -> None:
    # What the failed run did: three reads of the same cached render.
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    with pytest.raises(daily_job.JobError, match="/stores/8 \\(data-source='portal-fixture'"):
        daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert cached_portal.reads("/stores/8") == 3
    assert cached_portal.render_count["/stores/8"] == 1


def test_a_clean_run_clears_once_and_waits_for_nothing(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    assert revalidate() == 0
    assert cached_portal.clears() == 1
    assert sleeps == []
    got = outputs()
    assert (got["revalidate_reclears"], got["revalidate_recovery_rounds"],
            got["revalidate_retries"], got["revalidate_fallback_pages"]) == ("0", "0", "0", "")


def test_a_page_that_falls_back_twice_recovers_in_the_second_round(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/departments/3"] = ["portal-fixture", "portal-fixture", "database"]
    assert revalidate() == 0
    assert sleeps == [RECOVERY_WAIT, *READ_WAITS, RECOVERY_WAIT,
                      daily_job.RECOVERY_READ_WAIT_SECONDS]
    assert outputs()["revalidate_recovery_rounds"] == "2"


def test_a_page_that_keeps_falling_back_fails_after_the_rounds_and_says_so(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/departments/3"] = ["portal-fixture"]
    with pytest.raises(daily_job.JobError) as failure:
        revalidate()
    assert f"after {daily_job.RECOVERY_ROUNDS} recovery round(s)" in str(failure.value)
    assert "/departments/3 (data-source='portal-fixture'" in str(failure.value)
    assert sleeps == [RECOVERY_WAIT, *READ_WAITS] * daily_job.RECOVERY_ROUNDS
    assert cached_portal.clears() == 1
    got = outputs()
    assert got["revalidate_recovery_rounds"] == str(daily_job.RECOVERY_ROUNDS)
    assert got["revalidate_fallback_pages"] == "/departments/3"


def test_two_pages_that_fell_back_are_each_named_once(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    cached_portal.renders["/departments/1"] = ["portal-fixture", "database"]
    assert revalidate() == 0
    got = outputs()
    assert got["revalidate_recovery_rounds"] == "1"
    assert got["revalidate_fallback_pages"] == "/stores/8 /departments/1"


def test_a_page_with_another_date_is_cleared_again(
    cached_portal: CachingPortal, sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    outputs: Callable[[], dict[str, str]],
) -> None:
    # Waiting cannot help it: a page built from the database is kept
    # until the next clear.
    stale_once(cached_portal, monkeypatch)
    assert revalidate() == 0
    assert cached_portal.clears() == 2
    assert sleeps == [daily_job.RECLEAR_FIRST_WAIT_SECONDS]
    assert outputs()["revalidate_reclears"] == "1"


def test_the_reclear_waits_double_and_stay_within_one_budget() -> None:
    waits = daily_job.reclear_waits()
    assert waits == [30, 60, 120]
    assert sum(waits) == daily_job.RECLEAR_WAIT_BUDGET_SECONDS
    assert daily_job.reclear_waits(100) == [30, 60, 10]


def test_a_reclear_into_an_api_on_its_fixtures_fails_at_once(
    cached_portal: CachingPortal, sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    outputs: Callable[[], dict[str, str]],
) -> None:
    stale_once(cached_portal, monkeypatch)
    ok: Response = (200, {}, f'{{"revalidated": true, "data_through": "{THROUGH}"}}')
    refused: Response = (409, {}, '{"revalidated": false, "reason": "upstream_serving_fixtures"}')
    cached_portal.clear_answers = [ok, refused]
    with pytest.raises(daily_job.JobError, match="serving its bundled fixtures"):
        revalidate()
    assert cached_portal.clears() == 2
    assert outputs()["revalidate_reclears"] == "1"


def test_a_cold_portal_on_the_reclear_is_waited_out_and_counted(
    cached_portal: CachingPortal, sleeps: list[float], monkeypatch: pytest.MonkeyPatch,
    outputs: Callable[[], dict[str, str]],
) -> None:
    stale_once(cached_portal, monkeypatch)
    ok: Response = (200, {}, f'{{"revalidated": true, "data_through": "{THROUGH}"}}')
    cold: Response = (502, {}, '{"revalidated": false, "reason": "upstream_unavailable"}')
    cached_portal.clear_answers = [ok, cold, ok]
    assert revalidate() == 0
    assert sleeps == [30, 5]
    got = outputs()
    assert (got["revalidate_reclears"], got["revalidate_retries"]) == ("1", "1")


def test_a_missing_page_fails_without_a_reclear(
    cached_portal: CachingPortal, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = cached_portal.__call__

    def missing(method: str, url: str, headers: dict[str, str] | None = None) -> Response:
        if url == PORTAL + "/stores/2":
            cached_portal.calls.append((method, url))
            return 404, {}, "not found"
        return real(method, url, headers)

    monkeypatch.setattr(daily_job, "_http", missing)
    with pytest.raises(daily_job.JobError, match="/stores/2 \\(status 404\\)"):
        revalidate()
    assert cached_portal.clears() == 1
    assert cached_portal.reads("/stores/2") == daily_job.PAGE_ATTEMPTS
