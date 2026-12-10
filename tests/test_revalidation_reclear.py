"""A page the portal rendered from its fixtures while the API was slow is
cached, under the data tag, for 300 seconds. Reading it again only returns
the cached render; clearing the tag again drops it. These tests replay the
scheduled run that failed with one store page built from the fixtures:
the job must clear the portal again, wait for the API, warm every page
again, and say how often it did so."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

import daily_job
import pytest
from conftest import API, PAGES, CachingPortal, Response

PORTAL = "https://portal.example"
THROUGH = "2026-01-03"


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


def test_a_store_page_built_from_the_fixtures_is_cleared_again_and_recovers(
    cached_portal: CachingPortal, sleeps: list[float], outputs: Callable[[], dict[str, str]]
) -> None:
    # The run of 2026-12-04 22:44 UTC: the first render of /stores/8 fell
    # back to the portal's fixtures; the API answered in time afterwards.
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    assert revalidate() == 0
    assert cached_portal.clears() == 2
    assert cached_portal.render_count["/stores/8"] == 2
    # A clear drops every page, so every page is warmed again after it.
    assert all(cached_portal.reads(p) == 2 for p in PAGES)
    assert sleeps == [daily_job.RECLEAR_FIRST_WAIT_SECONDS]
    got = outputs()
    assert got["revalidate_reclears"] == "1"
    assert got["revalidate_fallback_pages"] == "/stores/8"


def test_the_old_retries_only_read_the_cached_fallback_again(
    cached_portal: CachingPortal, sleeps: list[float]
) -> None:
    # What the failed run did: three reads of the same cached render.
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    with pytest.raises(daily_job.JobError, match="/stores/8 \\(data-source='portal-fixture'"):
        daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert cached_portal.reads("/stores/8") == 3
    assert cached_portal.render_count["/stores/8"] == 1


def test_a_clean_run_clears_once_and_reports_no_reclear(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    assert revalidate() == 0
    assert cached_portal.clears() == 1
    assert sleeps == []
    got = outputs()
    assert (got["revalidate_reclears"], got["revalidate_retries"],
            got["revalidate_fallback_pages"]) == ("0", "0", "")


def test_the_reclear_waits_double_and_stay_within_one_budget() -> None:
    waits = daily_job.reclear_waits()
    assert waits == [30, 60, 120]
    assert sum(waits) == daily_job.RECLEAR_WAIT_BUDGET_SECONDS
    assert daily_job.reclear_waits(100) == [30, 60, 10]


def test_a_page_that_keeps_falling_back_fails_after_the_budget_and_says_so(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/departments/3"] = ["portal-fixture"]
    with pytest.raises(daily_job.JobError) as failure:
        revalidate()
    assert "after 3 re-clear(s)" in str(failure.value)
    assert "/departments/3 (data-source='portal-fixture'" in str(failure.value)
    assert sleeps == daily_job.reclear_waits()
    assert cached_portal.clears() == 4
    got = outputs()
    assert got["revalidate_reclears"] == "3"
    assert got["revalidate_fallback_pages"] == "/departments/3"


def test_a_page_with_another_date_is_cleared_again_too(
    cached_portal: CachingPortal, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A render cached before this run's data was visible shows the day before.
    first = {"done": False}
    real = cached_portal.__call__

    def stale_first(method: str, url: str, headers: dict[str, str] | None = None):
        status, hdrs, body = real(method, url, headers)
        if url == PORTAL + "/exceptions" and not first["done"]:
            first["done"] = True
            cached_portal.cache["/exceptions"] = body.replace(THROUGH, "2026-01-02")
            return status, hdrs, cached_portal.cache["/exceptions"]
        return status, hdrs, body

    monkeypatch.setattr(daily_job, "_http", stale_first)
    assert revalidate() == 0
    assert cached_portal.clears() == 2


def test_each_page_that_fell_back_is_named_once_across_passes(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    # /stores/8 on the first pass, then /departments/1 on the second.
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    cached_portal.renders["/departments/1"] = ["database", "portal-fixture", "database"]
    assert revalidate() == 0
    assert sleeps == [30, 60]
    got = outputs()
    assert got["revalidate_reclears"] == "2"
    assert got["revalidate_fallback_pages"] == "/stores/8 /departments/1"


def test_a_reclear_into_an_api_on_its_fixtures_fails_at_once(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    ok: Response = (200, {}, f'{{"revalidated": true, "data_through": "{THROUGH}"}}')
    refused: Response = (409, {}, '{"revalidated": false, "reason": "upstream_serving_fixtures"}')
    cached_portal.clear_answers = [ok, refused]
    with pytest.raises(daily_job.JobError, match="serving its bundled fixtures"):
        revalidate()
    assert cached_portal.clears() == 2
    assert outputs()["revalidate_reclears"] == "1"


def test_a_cold_portal_on_the_reclear_is_waited_out_and_counted(
    cached_portal: CachingPortal, sleeps: list[float],
    outputs: Callable[[], dict[str, str]],
) -> None:
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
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

    def missing(method: str, url: str, headers: dict[str, str] | None = None):
        if url == PORTAL + "/stores/2":
            cached_portal.calls.append((method, url))
            return 404, {}, "not found"
        return real(method, url, headers)

    monkeypatch.setattr(daily_job, "_http", missing)
    with pytest.raises(daily_job.JobError, match="/stores/2 \\(status 404\\)"):
        revalidate()
    assert cached_portal.clears() == 1
    assert cached_portal.reads("/stores/2") == daily_job.PAGE_ATTEMPTS
