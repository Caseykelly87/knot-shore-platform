"""The pages a run warms and checks come from the API at run time: the
five index and insight pages, then a drilldown for every store the API
lists in /summary/stores and every department in /summary/departments.
A store that opened after the portal's last build is listed by the API
from its opening day, so it is warmed and checked from that day on.

After a clear, the first page is requested alone (it wakes the API and
the database once), then the rest PAGE_CONCURRENCY at a time, and each
page's time is logged."""

from __future__ import annotations

import argparse
import json
import re
import threading
from collections.abc import Callable
from pathlib import Path

import daily_job
import pytest
from conftest import (
    API,
    PAGES,
    CachingPortal,
    FakeHttp,
    PageHtml,
    Response,
    list_answers,
    page_html,
)

PORTAL = "https://portal.example"
THROUGH = "2026-01-03"


def lists(http: FakeHttp, **kwargs: tuple[int, ...]) -> None:
    for url, answer in list_answers(**kwargs).items():
        http.on(url, answer)


def test_the_list_is_the_index_pages_then_every_store_and_department_the_api_lists(
    http: FakeHttp, sleeps: list[float]
) -> None:
    lists(http, store_ids=(3, 1, 25, 2), department_ids=(2, 1))
    assert daily_job.warm_list(API) == (
        "/", "/stores", "/departments", "/exceptions", "/about/detection-quality",
        "/stores/1", "/stores/2", "/stores/3", "/stores/25",
        "/departments/1", "/departments/2",
    )


def test_the_list_for_the_reference_chain_is_its_23_pages(
    http: FakeHttp, sleeps: list[float]
) -> None:
    lists(http)
    assert daily_job.warm_list(API + "/") == PAGES
    assert len(PAGES) == 23


@pytest.mark.parametrize(("url", "body"), [
    (API + "/summary/stores", {"stores": []}),
    (API + "/summary/departments", {"departments": []}),
    (API + "/summary/stores", {"rows": [{"store_id": 1}]}),
    (API + "/summary/stores", {"stores": [{"store_name": "no id"}]}),
    (API + "/summary/departments", {"departments": [{"department_id": "one"}]}),
])
def test_a_list_that_names_no_page_fails_the_step(
    url: str, body: dict[str, object], http: FakeHttp, sleeps: list[float]
) -> None:
    lists(http)
    http.on(url, (200, {}, json.dumps(body)))
    with pytest.raises(daily_job.JobError, match=re.escape(url.removeprefix(API))):
        daily_job.warm_list(API)


class SlowPortal:
    """Every page answers from the database after a short hold, and the
    portal records how many requests were in flight at once and the order
    requests started and ended."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.in_flight = 0
        self.most = 0
        self.events: list[tuple[str, str]] = []

    def __call__(self, method: str, url: str,
                 headers: dict[str, str] | None = None) -> Response:
        path = url.removeprefix(PORTAL)
        with self.lock:
            self.in_flight += 1
            self.most = max(self.most, self.in_flight)
            self.events.append(("start", path))
        threading.Event().wait(0.02)
        with self.lock:
            self.in_flight -= 1
            self.events.append(("end", path))
        return 200, {}, page_html(through=THROUGH)


def test_the_first_page_is_rendered_alone_then_four_at_a_time(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    portal = SlowPortal()
    monkeypatch.setattr(daily_job, "_http", portal)
    pages = (*daily_job.INDEX_PAGES, *(f"/stores/{n}" for n in range(1, 27)),
             *(f"/departments/{n}" for n in range(1, 11)))
    wrong = daily_job.warm_pages(PORTAL, THROUGH, daily_job.RevalidationLog(), pages)
    assert wrong == []
    assert portal.events[:2] == [("start", "/"), ("end", "/")]
    assert portal.most == daily_job.PAGE_CONCURRENCY == 4
    assert sorted(path for event, path in portal.events if event == "end") == sorted(pages)


def test_the_check_after_the_warm_up_also_reads_four_at_a_time(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    portal = SlowPortal()
    monkeypatch.setattr(daily_job, "_http", portal)
    daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert portal.most == 4


def test_each_page_logs_how_long_it_took(
    http: FakeHttp, html: PageHtml, sleeps: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    for path in PAGES:
        http.on(PORTAL + path, (200, {}, html()))
    daily_job.warm_pages(PORTAL, THROUGH, daily_job.RevalidationLog(), PAGES)
    out = capsys.readouterr().out
    for path in PAGES:
        assert re.search(rf"^page {re.escape(path)}: database through {THROUGH} "
                         r"\(\d+ ms\)$", out, re.M), path


def test_problems_are_reported_in_the_lists_order(
    http: FakeHttp, html: PageHtml, sleeps: list[float]
) -> None:
    for path in PAGES:
        http.on(PORTAL + path, (200, {}, html()))
    for path in ("/departments/9", "/stores/2", "/exceptions"):
        http.on(PORTAL + path, (200, {}, html(source="portal-fixture")))
    wrong = daily_job.warm_pages(PORTAL, THROUGH, daily_job.RevalidationLog(), PAGES)
    assert [w.split(" ", 1)[0] for w in wrong] == ["/exceptions", "/stores/2", "/departments/9"]


@pytest.fixture
def outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], dict[str, str]]:
    path = tmp_path / "github_output"
    path.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    return lambda: dict(line.partition("=")[::2]
                        for line in path.read_text(encoding="utf-8").splitlines())


def test_revalidation_warms_a_store_that_opened_after_the_portal_was_built(
    cached_portal: CachingPortal, sleeps: list[float], outputs: Callable[[], dict[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cached_portal.api = list_answers(store_ids=(*range(1, 25), 25))
    args = argparse.Namespace(portal_url=PORTAL, api_url=API, through=daily_job._iso(THROUGH))
    assert daily_job.cmd_revalidate(args) == 0
    assert cached_portal.reads("/stores/25") == 1
    # The lists are read after the clear, from the API the portal just woke.
    calls = [url for _, url in cached_portal.calls]
    assert calls.index(API + "/summary/stores") > calls.index(PORTAL + "/api/revalidate")
    got = outputs()
    assert got["revalidate_pages"] == str(5 + 25 + 10)
    assert "warming 40 pages (5 index pages, 25 stores, 10 departments)" in capsys.readouterr().out


def test_a_page_is_recovered_without_reading_the_lists_again(
    cached_portal: CachingPortal, sleeps: list[float]
) -> None:
    cached_portal.renders["/stores/8"] = ["portal-fixture", "database"]
    args = argparse.Namespace(portal_url=PORTAL, api_url=API, through=daily_job._iso(THROUGH))
    assert daily_job.cmd_revalidate(args) == 0
    assert cached_portal.clears() == 1
    assert sum(1 for _, url in cached_portal.calls if url == API + "/summary/stores") == 1


def test_verify_checks_the_pages_the_api_lists(
    http: FakeHttp, html: PageHtml, sleeps: list[float]
) -> None:
    lists(http, store_ids=(1, 2, 25))
    http.on(API + "/freshness", (200, {}, json.dumps({
        "source": "database", "data_through": THROUGH,
        "last_run": {"run_id": 4, "status": "succeeded"}})))
    pages = daily_job.warm_list(API)
    for path in pages:
        http.on(PORTAL + path, (200, {}, html()))
    args = argparse.Namespace(api_url=API, portal_url=PORTAL,
                              through=daily_job._iso(THROUGH), run_id=4)
    assert daily_job.cmd_verify(args) == 0
    assert http.count(PORTAL + "/stores/25") == 1


# What the API answers while its database is configured but not serving:
# no answer from its bundled files for a list that reaches the present.
NOT_SERVING = (503, {"Retry-After": "30"}, json.dumps({
    "detail": "The database is not serving and the bundled files end on 2025-12-31, "
              "so this range cannot be answered. Retry shortly.",
    "reason": "unreachable", "data_through": "2025-12-31"}))


def test_a_list_the_api_cannot_serve_is_waited_out_with_its_retry_after(
    http: FakeHttp, sleeps: list[float]
) -> None:
    lists(http, store_ids=(1, 2))
    good = http.script[API + "/summary/stores"][0]
    http.on(API + "/summary/stores", NOT_SERVING, good)
    pages = daily_job.warm_list(API)
    assert "/stores/2" in pages
    assert sleeps == [30.0]


def test_a_list_the_api_never_serves_fails_the_step_instead_of_warming_nothing(
    http: FakeHttp, sleeps: list[float]
) -> None:
    lists(http)
    http.on(API + "/summary/stores", NOT_SERVING)
    with pytest.raises(daily_job.JobError, match="/summary/stores answered 503"):
        daily_job.warm_list(API)
    assert sleeps and all(wait <= 30.0 for wait in sleeps)


def test_verify_fails_while_the_api_answers_from_its_files(
    http: FakeHttp, sleeps: list[float]
) -> None:
    http.on(API + "/freshness", (200, {}, json.dumps({
        "source": "fixture", "reason": "unreachable", "data_through": "2025-12-31",
        "last_run": None, "stale": True})))
    args = argparse.Namespace(api_url=API, portal_url=PORTAL,
                              through=daily_job._iso(THROUGH), run_id=None)
    with pytest.raises(daily_job.JobError, match="source 'fixture' \\(unreachable\\)"):
        daily_job.cmd_verify(args)
    assert not [url for _, url in http.calls if url.startswith(PORTAL)]
