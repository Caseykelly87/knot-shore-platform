"""check_pages: each page the portal lists to warm must answer 200 and say,
in its first element with data-source, that it was built from the database
through the expected date."""

from __future__ import annotations

import daily_job
import pytest
from conftest import FakeHttp, PageHtml

PORTAL = "https://portal.example"
THROUGH = "2026-01-03"


def all_pages(http: FakeHttp, html: str) -> None:
    for path in daily_job.PAGES_TO_WARM:
        http.on(PORTAL + path, (200, {}, html))


def test_the_list_holds_the_index_pages_and_every_drilldown() -> None:
    pages = daily_job.PAGES_TO_WARM
    assert len(pages) == len(set(pages)) == 23
    assert pages[:5] == ("/", "/stores", "/departments", "/exceptions",
                         "/about/detection-quality")
    assert {f"/stores/{n}" for n in range(1, 9)} <= set(pages)
    assert {f"/departments/{n}" for n in range(1, 11)} <= set(pages)


def test_every_page_built_from_the_database_passes(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    daily_job.check_pages(PORTAL + "/", THROUGH)
    assert len(http.calls) == 23
    assert sleeps == []


def test_attributes_are_read_whatever_their_order_and_from_the_first_element() -> None:
    page = (
        '<div><span data-through="2026-01-03" data-source="database" class="x">a</span>'
        '<span data-source="portal-fixture" data-through="2025-12-31">b</span></div>'
    )
    tag = daily_job.FRESHNESS_ATTRS.search(page)
    assert tag is not None
    assert 'data-source="database"' in tag.group(0)


def test_a_page_from_the_fixtures_fails_after_three_tries(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    http.on(PORTAL + "/stores/4", (200, {}, html(source="portal-fixture")))
    with pytest.raises(daily_job.JobError) as failure:
        daily_job.check_pages(PORTAL, THROUGH)
    assert "/stores/4 (data-source='portal-fixture'" in str(failure.value)
    assert http.count(PORTAL + "/stores/4") == daily_job.PAGE_ATTEMPTS == 3
    assert sleeps == [5, 10]


def test_a_page_with_an_older_date_fails(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    http.on(PORTAL + "/departments/10", (200, {}, html(through="2026-01-02")))
    with pytest.raises(daily_job.JobError, match="data-through='2026-01-02'"):
        daily_job.check_pages(PORTAL, THROUGH)


def test_a_page_without_a_freshness_element_fails(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    http.on(PORTAL + "/exceptions", (200, {}, "<html><body>no attributes</body></html>"))
    with pytest.raises(daily_job.JobError, match="/exceptions \\(no element with data-source\\)"):
        daily_job.check_pages(PORTAL, THROUGH)


def test_a_page_that_recovers_on_a_later_try_passes(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    http.on(PORTAL + "/", (200, {}, html(source="portal-fixture")), (200, {}, html()))
    daily_job.check_pages(PORTAL, THROUGH)
    assert http.count(PORTAL + "/") == 2
    assert sleeps == [5]


def test_a_404_page_fails_and_names_its_status(
    http: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    all_pages(http, html())
    http.on(PORTAL + "/stores/8", (404, {}, "not found"))
    with pytest.raises(daily_job.JobError, match="/stores/8 \\(status 404\\)"):
        daily_job.check_pages(PORTAL, THROUGH)
    assert http.count(PORTAL + "/stores/8") == 3
