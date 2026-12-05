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
from conftest import CachingPortal

PORTAL = "https://portal.example"
THROUGH = "2026-01-03"


def revalidate() -> int:
    args = argparse.Namespace(portal_url=PORTAL, through=daily_job._iso(THROUGH))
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
    assert all(cached_portal.reads(p) == 2 for p in daily_job.PAGES_TO_WARM)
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
        daily_job.check_pages(PORTAL, THROUGH)
    assert cached_portal.reads("/stores/8") == 3
    assert cached_portal.render_count["/stores/8"] == 1
