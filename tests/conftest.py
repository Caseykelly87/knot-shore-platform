"""Fixtures for the daily job's unit tests: a scripted HTTP function in
place of urllib, and no real waiting between attempts."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator

import daily_job
import pytest

Response = tuple[int, dict[str, str], str]

API = "https://api.example"
# The pages a run warms for a chain of eight stores and ten departments:
# the five index and insight pages, then each drilldown the API lists.
STORE_IDS = tuple(range(1, 9))
DEPARTMENT_IDS = tuple(range(1, 11))
PAGES = (
    *daily_job.INDEX_PAGES,
    *(f"/stores/{n}" for n in STORE_IDS),
    *(f"/departments/{n}" for n in DEPARTMENT_IDS),
)


def list_answers(store_ids: tuple[int, ...] = STORE_IDS,
                 department_ids: tuple[int, ...] = DEPARTMENT_IDS) -> dict[str, Response]:
    """The API's /summary/stores and /summary/departments, as much of each
    as the warm list reads."""
    stores = {"stores": [{"store_id": n, "store_name": f"Store {n}"} for n in store_ids]}
    departments = {"departments": [{"department_id": n} for n in department_ids]}
    return {
        API + "/summary/stores": (200, {}, json.dumps(stores)),
        API + "/summary/departments": (200, {}, json.dumps(departments)),
    }


class FakeHttp:
    """Answers each request from a script of responses per URL, in order,
    repeating the last one, and records every request."""

    def __init__(self) -> None:
        self.script: dict[str, list[Response]] = {}
        self.calls: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def on(self, url: str, *responses: Response) -> None:
        self.script[url] = list(responses)

    def __call__(
        self, method: str, url: str, headers: dict[str, str] | None = None
    ) -> Response:
        with self.lock:
            self.calls.append((method, url))
            answers = self.script.get(url)
            if not answers:
                return 0, {}, "URLError"
            return answers.pop(0) if len(answers) > 1 else answers[0]

    def count(self, url: str) -> int:
        return sum(1 for _, called in self.calls if called == url)


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeHttp]:
    fake = FakeHttp()
    monkeypatch.setattr(daily_job, "_http", fake)
    yield fake


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Records each wait instead of sleeping; the job's backoff is the
    default schedule unless a test sets DAILY_JOB_RETRY_DELAYS."""
    waited: list[float] = []
    monkeypatch.setattr(daily_job.time, "sleep", waited.append)
    monkeypatch.delenv("DAILY_JOB_RETRY_DELAYS", raising=False)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    return waited


def page_html(source: str = "database", through: str = "2026-01-03") -> str:
    return (
        "<html><body><main>"
        f'<p class="freshness" data-stale="false" data-source="{source}" '
        f'data-through="{through}">Data through {through}</p>'
        "</main></body></html>"
    )


PageHtml = Callable[..., str]


@pytest.fixture
def html() -> PageHtml:
    return page_html


class CachingPortal:
    """The portal as the revalidation sees it (Next 14.2, the portal's
    lib/upstream.ts and lib/page-data.ts): POST /api/revalidate clears the
    data tag, which drops every cached page; a GET of a page that is not
    cached renders it and caches the render, whether it came from the
    database or, when the API was slow, from the portal's fixtures; a GET
    of a cached page returns the cached render. The fallback render is
    kept for 300 s, longer than any of the job's waits, so it is modelled
    as kept until the next clear.

    ``renders[path]`` lists what each successive render of a page shows
    ("database" or "portal-fixture"), repeating the last; pages not listed
    always render from the database. ``clear_answers`` scripts the
    revalidate route's answers the same way."""

    def __init__(self, base: str, through: str) -> None:
        self.base = base
        self.through = through
        self.renders: dict[str, list[str]] = {}
        self.clear_answers: list[Response] = []
        self.cache: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []
        self.render_count: dict[str, int] = {}
        self.api = list_answers()
        self.lock = threading.Lock()

    def __call__(
        self, method: str, url: str, headers: dict[str, str] | None = None
    ) -> Response:
        with self.lock:
            return self._answer(method, url)

    def _answer(self, method: str, url: str) -> Response:
        self.calls.append((method, url))
        if url in self.api:
            return self.api[url]
        path = url[len(self.base):] or "/"
        if method == "POST" and path == "/api/revalidate":
            answer = (self.clear_answers.pop(0) if len(self.clear_answers) > 1
                      else self.clear_answers[0] if self.clear_answers
                      else (200, {}, f'{{"revalidated": true, "data_through": "{self.through}"}}'))
            if answer[0] == 200:
                self.cache.clear()
            return answer
        if path not in self.cache:
            queue = self.renders.get(path, ["database"])
            source = queue.pop(0) if len(queue) > 1 else queue[0]
            through = self.through if source == "database" else "2025-12-31"
            self.cache[path] = page_html(source=source, through=through)
            self.render_count[path] = self.render_count.get(path, 0) + 1
        return 200, {}, self.cache[path]

    def clears(self) -> int:
        return sum(1 for m, u in self.calls if m == "POST")

    def reads(self, path: str) -> int:
        return sum(1 for m, u in self.calls if m == "GET" and u == self.base + path)


@pytest.fixture
def cached_portal(monkeypatch: pytest.MonkeyPatch) -> Iterator[CachingPortal]:
    fake = CachingPortal("https://portal.example", "2026-01-03")
    monkeypatch.setattr(daily_job, "_http", fake)
    monkeypatch.setenv("REVALIDATE_SECRET", "test-token")
    yield fake
