"""How the daily job answers each status from the portal's revalidate
route and from the pages it warms. A cold API makes the portal answer 502
(it could not read /freshness in time), and a gateway can answer 504;
both are waited out with the job's backoff. A 503 from the revalidate
route means revalidation is switched off in the portal and a 401 means
the token is wrong: waiting cannot fix either, so they fail at once."""

from __future__ import annotations

import argparse
import json

import daily_job
import pytest
from conftest import API, PAGES, FakeHttp, PageHtml, list_answers

PORTAL = "https://portal.example"
REVALIDATE = PORTAL + "/api/revalidate"
THROUGH = "2026-01-03"
DEFAULT_BACKOFF = [5, 10, 20, 40, 60, 60]


def ok_body() -> str:
    return json.dumps({"revalidated": True, "data_through": THROUGH})


def reason_body(reason: str) -> str:
    return json.dumps({"reason": reason})


@pytest.fixture
def portal(
    http: FakeHttp, html: PageHtml, monkeypatch: pytest.MonkeyPatch
) -> FakeHttp:
    monkeypatch.setenv("REVALIDATE_SECRET", "test-token")
    for path in PAGES:
        http.on(PORTAL + path, (200, {}, html()))
    for url, answer in list_answers().items():
        http.on(url, answer)
    return http


def revalidate() -> int:
    args = argparse.Namespace(portal_url=PORTAL, api_url=API, through=daily_job._iso(THROUGH))
    return daily_job.cmd_revalidate(args)


@pytest.mark.parametrize(
    ("status", "body", "retry"),
    [
        (0, "URLError", True),
        (409, reason_body("run_in_progress"), True),
        (502, reason_body("upstream_unavailable"), True),
        (504, "Gateway Timeout", True),
        (401, reason_body("unauthorized"), False),
        (503, reason_body("revalidation_disabled"), False),
        (409, reason_body("upstream_serving_fixtures"), False),
        (500, "Internal Server Error", False),
        (404, "Not Found", False),
    ],
)
def test_retry_table(status: int, body: str, retry: bool) -> None:
    reason = daily_job._reason(body)
    assert daily_job.revalidate_decision(status, reason)[0] is retry


@pytest.mark.parametrize("status", [502, 504])
def test_a_gateway_error_is_retried_then_the_pages_are_warmed(
    status: int, portal: FakeHttp, sleeps: list[float]
) -> None:
    portal.on(REVALIDATE, (status, {}, reason_body("upstream_unavailable")),
              (200, {}, ok_body()))
    assert revalidate() == 0
    assert portal.count(REVALIDATE) == 2
    assert sleeps == [5]
    assert portal.count(PORTAL + "/departments/10") == 1


def test_a_502_that_never_clears_fails_after_the_whole_backoff(
    portal: FakeHttp, sleeps: list[float]
) -> None:
    portal.on(REVALIDATE, (502, {}, reason_body("upstream_unavailable")))
    with pytest.raises(daily_job.JobError, match="could not read the API's /freshness \\(502\\)"):
        revalidate()
    assert portal.count(REVALIDATE) == len(DEFAULT_BACKOFF) + 1
    assert sleeps == DEFAULT_BACKOFF


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (503, reason_body("revalidation_disabled"), "revalidation is disabled \\(503"),
        (401, reason_body("unauthorized"), "refused the token \\(401\\)"),
        (409, reason_body("upstream_serving_fixtures"), "serving its bundled fixtures"),
    ],
)
def test_a_setting_problem_fails_at_once(
    status: int, body: str, message: str, portal: FakeHttp, sleeps: list[float]
) -> None:
    portal.on(REVALIDATE, (status, {"Retry-After": "1"}, body))
    with pytest.raises(daily_job.JobError, match=message):
        revalidate()
    assert portal.count(REVALIDATE) == 1
    assert sleeps == []


def test_a_run_in_progress_is_waited_out(portal: FakeHttp, sleeps: list[float]) -> None:
    portal.on(REVALIDATE, (409, {}, reason_body("run_in_progress")),
              (409, {}, reason_body("run_in_progress")), (200, {}, ok_body()))
    assert revalidate() == 0
    assert sleeps == [5, 10]


def test_the_backoff_can_be_set_from_the_environment(
    portal: FakeHttp, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DAILY_JOB_RETRY_DELAYS", "0.1, 0.2")
    portal.on(REVALIDATE, (504, {}, "Gateway Timeout"))
    with pytest.raises(daily_job.JobError, match="504"):
        revalidate()
    assert sleeps == [0.1, 0.2]


def test_a_page_behind_a_cold_api_is_retried_with_the_whole_backoff(
    portal: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    # Three 502s would use up a page's three tries for other problems.
    portal.on(PORTAL + "/stores/3", (502, {}, ""), (502, {}, ""), (504, {}, ""),
              (200, {}, html()))
    daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert portal.count(PORTAL + "/stores/3") == 4
    assert sleeps == [5, 10, 20]


def test_a_page_that_keeps_answering_504_fails_after_the_whole_backoff(
    portal: FakeHttp, sleeps: list[float]
) -> None:
    portal.on(PORTAL + "/departments/2", (504, {}, ""))
    with pytest.raises(daily_job.JobError, match="/departments/2 \\(status 504\\)"):
        daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert portal.count(PORTAL + "/departments/2") == len(DEFAULT_BACKOFF) + 1


def test_a_fixture_page_still_gets_three_tries_after_a_gateway_error(
    portal: FakeHttp, sleeps: list[float], html: PageHtml
) -> None:
    portal.on(PORTAL + "/", (502, {}, ""), *[(200, {}, html(source="portal-fixture"))] * 3)
    with pytest.raises(daily_job.JobError, match="data-source='portal-fixture'"):
        daily_job.check_pages(PORTAL, THROUGH, PAGES)
    assert portal.count(PORTAL + "/") == 4


@pytest.mark.parametrize("value", ["-1", "-0.5", "nan", "NaN", "inf", "-inf", "soon"])
def test_a_retry_after_that_is_not_a_usable_wait_stays_within_bounds(value: str) -> None:
    wait = daily_job._retry_after({"Retry-After": value}, default=5)
    assert 0 <= wait <= 30


@pytest.mark.parametrize(
    ("value", "wait"), [("-1", 0), ("nan", 5), ("inf", 5), ("12", 12), ("90", 30)]
)
def test_retry_after_is_clamped_to_zero_and_the_cap(value: str, wait: float) -> None:
    assert daily_job._retry_after({"Retry-After": value}, default=5) == wait


@pytest.mark.parametrize("value", ["-1", "nan"])
def test_a_503_with_an_unusable_retry_after_is_waited_out(
    value: str, http: FakeHttp, sleeps: list[float]
) -> None:
    http.on(API + "/freshness", (503, {"Retry-After": value}, "busy"), (200, {}, "{}"))
    assert daily_job._get_json(API + "/freshness", "the API's /freshness") == {}
    assert len(sleeps) == 1
    assert 0 <= sleeps[0] <= 30
