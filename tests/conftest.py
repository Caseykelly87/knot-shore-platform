"""Fixtures for the daily job's unit tests: a scripted HTTP function in
place of urllib, and no real waiting between attempts."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import daily_job
import pytest

Response = tuple[int, dict[str, str], str]


class FakeHttp:
    """Answers each request from a script of responses per URL, in order,
    repeating the last one, and records every request."""

    def __init__(self) -> None:
        self.script: dict[str, list[Response]] = {}
        self.calls: list[tuple[str, str]] = []

    def on(self, url: str, *responses: Response) -> None:
        self.script[url] = list(responses)

    def __call__(
        self, method: str, url: str, headers: dict[str, str] | None = None
    ) -> Response:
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
