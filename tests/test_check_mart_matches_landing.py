"""scripts/check_mart_matches_landing.py: two API instances, one on the
dbt marts and one that can read only the landing tables, must give the
same figures for every /summary request. The HTTP calls are replaced by
a scripted stack, so nothing here needs a network or a database."""

from __future__ import annotations

import copy
from typing import Any

import check_mart_matches_landing as checker
import pytest

MART = "http://mart:8000"
LANDING = "http://landing:8000"
THROUGH = "2026-01-03"


def stamped(body: dict[str, Any], source: str) -> dict[str, Any]:
    return {
        **copy.deepcopy(body),
        "served_from": source,
        "freshness": {
            "source": "database", "data_through": THROUGH, "stale": False,
            "last_run": {"run_id": 7, "status": "succeeded"},
            "as_of": "2026-01-04T10:00:00Z",
        },
    }


BODIES: dict[str, dict[str, Any]] = {
    "/summary/dashboard": {"window": {"start": "2024-01-01", "end": THROUGH}, "totals": {"s": 1.5}},
    "/summary/stores": {"stores": [{"store_id": 2}, {"store_id": 1}]},
    "/summary/stores/1": {"store": {"store_id": 1}, "total": 10.25},
    "/summary/stores/2": {"store": {"store_id": 2}, "total": 20.5},
    "/summary/departments": {"departments": [{"department_id": 4}]},
    "/summary/departments/4": {"department_id": 4, "net_sales": 3.0},
    "/summary/exceptions": {"window": {"start": "2024-02-03", "end": THROUGH}, "items": []},
}


class Stack:
    """Answers GETs for a mart-backed API and a landing-only API."""

    def __init__(self) -> None:
        self.bodies = {path: copy.deepcopy(body) for path, body in BODIES.items()}
        self.mart_source = "mart"
        self.landing_source = "landing"
        self.marts_current = True
        self.overrides: dict[tuple[str, str], tuple[int, Any]] = {}
        self.requests: list[str] = []
        self.failures_before_success: dict[str, int] = {}

    def health(self, base: str) -> dict[str, Any]:
        source = self.mart_source if base == MART else self.landing_source
        marts = {"store_day": {"readable": base == MART, "current": self.marts_current,
                               "data_through": THROUGH}}
        return {"status": "healthy", "grocery_pipeline": {
            "mode": "database", "served_from": source, "data_through": THROUGH,
            "marts": marts}}

    def __call__(self, url: str) -> tuple[int, Any]:
        self.requests.append(url)
        if (url, "") in self.overrides:
            return self.overrides[(url, "")]
        left = self.failures_before_success.get(url, 0)
        if left:
            self.failures_before_success[url] = left - 1
            return 503, None
        base, _, path = url.partition("8000")
        base += "8000"
        source = self.mart_source if base == MART else self.landing_source
        route = path.split("?")[0]
        if route == "/health":
            return 200, self.health(base)
        if route == "/freshness":
            return 200, stamped({}, source)["freshness"] | {"as_of": "x"}
        if route.startswith("/summary/exceptions"):
            return 200, stamped(self.bodies["/summary/exceptions"], source)
        if route in self.bodies:
            return 200, stamped(self.bodies[route], source)
        return 404, None


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> Stack:
    monkeypatch.setattr(checker.time, "sleep", lambda _seconds: None)
    return Stack()


def run(stack: Stack, **kwargs: Any) -> tuple[list[str], list[str]]:
    return checker.check(stack, MART, LANDING, through=THROUGH, **kwargs)


def test_equal_answers_from_the_two_paths_pass(stack: Stack) -> None:
    problems, lines = run(stack)
    assert problems == []
    assert "mart equals landing" in lines[-1]
    assert THROUGH in lines[-1]


def test_every_store_and_department_in_the_index_is_compared(stack: Stack) -> None:
    run(stack)
    for path in ("/summary/stores/1", "/summary/stores/2", "/summary/departments/4"):
        assert MART + path in stack.requests
        assert LANDING + path in stack.requests


def test_exceptions_are_compared_with_parameters_taken_from_the_data(stack: Stack) -> None:
    run(stack)
    asked = [u.removeprefix(MART) for u in stack.requests if u.startswith(MART + "/summary/exc")]
    assert "/summary/exceptions" in asked
    assert any("limit=5&offset=2" in path for path in asked)
    # The ranges come from the window the API reported, not from literals.
    assert any(f"end_date={THROUGH}" in path and "start_date=" in path for path in asked)


def test_a_figure_that_differs_is_reported_with_its_place(stack: Stack) -> None:
    original = stack.__call__

    def landing_off_by_a_cent(url: str) -> tuple[int, Any]:
        status, body = original(url)
        if url == LANDING + "/summary/stores/2":
            body["total"] = 20.51
        return status, body

    problems, _ = checker.check(
        landing_off_by_a_cent, MART, LANDING, through=THROUGH
    )
    assert len(problems) == 1
    assert "/summary/stores/2" in problems[0]
    assert "total" in problems[0] and "20.5" in problems[0] and "20.51" in problems[0]


def test_the_time_the_answer_was_made_is_not_compared(stack: Stack) -> None:
    original = stack.__call__

    def later_clock(url: str) -> tuple[int, Any]:
        status, body = original(url)
        if url.startswith(LANDING) and isinstance(body, dict) and "freshness" in body:
            body["freshness"]["as_of"] = "2026-01-04T10:00:09Z"
        return status, body

    problems, _ = checker.check(later_clock, MART, LANDING, through=THROUGH)
    assert problems == []


def test_a_freshness_difference_other_than_the_clock_is_reported(stack: Stack) -> None:
    original = stack.__call__

    def other_run(url: str) -> tuple[int, Any]:
        status, body = original(url)
        if url == LANDING + "/summary/dashboard":
            body["freshness"]["last_run"]["run_id"] = 8
        return status, body

    problems, _ = checker.check(other_run, MART, LANDING, through=THROUGH)
    assert len(problems) == 1 and "run_id" in problems[0]


def test_a_mart_api_that_answers_from_landing_fails_when_the_mart_is_expected(
    stack: Stack,
) -> None:
    stack.mart_source = "landing"
    problems, _ = run(stack)
    assert any("served_from" in p and "mart" in p for p in problems)


def test_the_landing_api_must_not_read_the_marts(stack: Stack) -> None:
    stack.landing_source = "mart"
    problems, _ = run(stack)
    assert any("landing" in p and "served_from" in p for p in problems)


def test_a_mart_that_is_not_current_is_reported_from_health(stack: Stack) -> None:
    stack.marts_current = False
    problems, _ = run(stack)
    assert any("store_day" in p and "current" in p for p in problems)


def test_the_stale_state_expects_both_to_answer_from_landing(stack: Stack) -> None:
    stack.mart_source = "landing"
    stack.marts_current = False
    problems, lines = run(stack, expect_source="landing")
    assert problems == []
    assert "landing" in lines[-1]


def test_the_expected_data_through_date_is_checked_on_both(stack: Stack) -> None:
    problems, _ = checker.check(stack, MART, LANDING, through="2026-01-02")
    assert any("data_through" in p and "2026-01-02" in p for p in problems)


def test_a_request_that_keeps_failing_is_a_problem_after_three_attempts(stack: Stack) -> None:
    stack.failures_before_success[LANDING + "/summary/departments/4"] = 9
    problems, _ = run(stack)
    assert any("/summary/departments/4" in p and "503" in p for p in problems)
    assert stack.requests.count(LANDING + "/summary/departments/4") == 3


def test_a_busy_answer_is_retried(stack: Stack) -> None:
    stack.failures_before_success[MART + "/summary/dashboard"] = 1
    problems, _ = run(stack)
    assert problems == []


def test_main_exits_one_and_names_the_problem(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.mart_source = "landing"
    monkeypatch.setattr(checker, "_http_get", stack)
    code = checker.main(["--mart-url", MART, "--landing-url", LANDING, "--through", THROUGH])
    assert code == 1
    assert "served_from" in capsys.readouterr().err


def test_main_prints_the_summary_with_its_label(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checker, "_http_get", stack)
    code = checker.main([
        "--mart-url", MART, "--landing-url", LANDING, "--through", THROUGH,
        "--label", "after the build",
    ])
    assert code == 0
    assert "mart check [after the build]: mart equals landing" in capsys.readouterr().out


def test_no_success_line_is_printed_when_a_figure_differs(stack: Stack) -> None:
    original = stack.__call__

    def landing_off(url: str) -> tuple[int, Any]:
        status, body = original(url)
        if url == LANDING + "/summary/dashboard":
            body["totals"]["s"] = 9.0
        return status, body

    problems, lines = checker.check(landing_off, MART, LANDING, through=THROUGH)
    assert problems
    assert not any("equals landing" in line for line in lines)


class Clock:
    """A clock that only moves when the check sleeps."""

    def __init__(self, on_sleep: Any = None) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        self.on_sleep = on_sleep

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))


def test_a_mart_answer_hidden_by_a_cached_landing_answer_is_polled_for(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API keeps a landing answer for a minute, so right after a build the
    mart instance may still answer from landing. The check waits for the
    switch, up to the time it is given, and then passes."""
    stack.mart_source = "landing"

    def cache_expires(sleeps: int) -> None:
        if sleeps == 3:
            stack.mart_source = "mart"

    clock = Clock(cache_expires)
    monkeypatch.setattr(checker.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(checker.time, "sleep", clock.sleep)
    problems, lines = checker.check(stack, MART, LANDING, through=THROUGH, wait=90, interval=5)
    assert problems == []
    assert "mart equals landing" in lines[-1]
    assert len(clock.sleeps) == 3


def test_without_a_wait_a_landing_answer_fails_at_once(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.mart_source = "landing"
    clock = Clock()
    monkeypatch.setattr(checker.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(checker.time, "sleep", clock.sleep)
    problems, _ = checker.check(stack, MART, LANDING, through=THROUGH)
    assert problems
    assert clock.sleeps == []


def test_the_wait_is_bounded_and_the_last_problems_are_reported(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.mart_source = "landing"
    clock = Clock()
    monkeypatch.setattr(checker.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(checker.time, "sleep", clock.sleep)
    problems, _ = checker.check(stack, MART, LANDING, through=THROUGH, wait=20, interval=5)
    assert any("served_from" in p for p in problems)
    assert sum(clock.sleeps) <= 20


def test_a_figure_that_differs_is_not_waited_for(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a mart that has not taken over yet is worth waiting for; two
    instances that both answer but disagree will not agree later."""
    original = stack.__call__

    def landing_off(url: str) -> tuple[int, Any]:
        status, body = original(url)
        if url == LANDING + "/summary/dashboard":
            body["totals"]["s"] = 9.0
        return status, body

    clock = Clock()
    monkeypatch.setattr(checker.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(checker.time, "sleep", clock.sleep)
    problems, _ = checker.check(landing_off, MART, LANDING, through=THROUGH, wait=60, interval=5)
    assert problems
    assert clock.sleeps == []
