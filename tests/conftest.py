"""Fixtures for the daily job's unit tests: a scripted HTTP function in
place of urllib, and no real waiting between attempts. Also the one bash
every test of a shell script runs (find_bash)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import PureWindowsPath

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
    lib/upstream.ts, lib/page-data.ts and lib/api-mode.ts): POST
    /api/revalidate clears the data tag, which drops every cached page; a
    GET of a page that is not cached renders it and caches the render. A
    render from the database is kept until the next clear. A render from
    the portal's fixtures (the API was slow) is kept for
    FALLBACK_RETRY_SECONDS; the first GET after that returns it once more
    and renders the page again in the background (stale while
    revalidate), here at once, so the next GET returns the new render.
    Time is the sum of the job's waits (``clock``).

    ``renders[path]`` lists what each successive render of a page shows
    ("database" or "portal-fixture"), repeating the last; pages not listed
    always render from the database. ``clear_answers`` scripts the
    revalidate route's answers the same way."""

    def __init__(self, base: str, through: str) -> None:
        self.base = base
        self.through = through
        self.renders: dict[str, list[str]] = {}
        self.clear_answers: list[Response] = []
        self.cache: dict[str, tuple[str, float | None]] = {}
        self.clock: Callable[[], float] = lambda: 0.0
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
            self._render(path)
            return 200, {}, self.cache[path][0]
        body, expires = self.cache[path]
        if expires is not None and self.clock() >= expires:
            self._render(path)
        return 200, {}, body

    def _render(self, path: str) -> None:
        queue = self.renders.get(path, ["database"])
        source = queue.pop(0) if len(queue) > 1 else queue[0]
        through = self.through if source == "database" else "2025-12-31"
        expires = None if source == "database" else self.clock() + FALLBACK_RETRY_SECONDS
        self.cache[path] = (page_html(source=source, through=through), expires)
        self.render_count[path] = self.render_count.get(path, 0) + 1

    def clears(self) -> int:
        return sum(1 for m, u in self.calls if m == "POST")

    def reads(self, path: str) -> int:
        return sum(1 for m, u in self.calls if m == "GET" and u == self.base + path)


# How long the portal keeps a page it built from its fixtures
# (lib/api-mode.ts).
FALLBACK_RETRY_SECONDS = 300


@pytest.fixture
def cached_portal(monkeypatch: pytest.MonkeyPatch,
                  sleeps: list[float]) -> Iterator[CachingPortal]:
    fake = CachingPortal("https://portal.example", "2026-01-03")
    fake.clock = lambda: sum(sleeps)
    monkeypatch.setattr(daily_job, "_http", fake)
    monkeypatch.setenv("REVALIDATE_SECRET", "test-token")
    yield fake


def windows_bash_candidates(exec_path: str | None, environ: Mapping[str, str],
                            on_path: str | None,
                            exists: Callable[[str], bool]) -> list[str]:
    """Where Git Bash's bash.exe may be, most likely first. Always the
    bash in Git's usr/bin: Git's bin/bash.exe is a launcher that puts
    mingw64/bin, which holds a real curl.exe, at the front of PATH, and
    System32's bash.exe is the WSL launcher, which runs a Linux bash that
    cannot read Windows paths."""
    def usr_bin_bash(root: PureWindowsPath) -> str:
        return str(root / "usr" / "bin" / "bash.exe")

    found: list[str] = []
    if exec_path:  # <git>/mingw64/libexec/git-core
        git_core = PureWindowsPath(exec_path)
        if len(git_core.parents) > 3:
            found.append(usr_bin_bash(git_core.parents[2]))
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if environ.get(var):
            found.append(usr_bin_bash(PureWindowsPath(environ[var], "Git")))
    if environ.get("LOCALAPPDATA"):
        found.append(usr_bin_bash(PureWindowsPath(environ["LOCALAPPDATA"], "Programs", "Git")))
    if on_path:
        bash = PureWindowsPath(on_path)
        system_root = PureWindowsPath(environ.get("SystemRoot", r"C:\Windows"))
        lowered = str(bash).lower()
        if not lowered.startswith(str(system_root).lower()) and "windowsapps" not in lowered:
            inner = usr_bin_bash(bash.parent.parent)
            found.append(inner if bash.parent.name.lower() == "bin" and exists(inner)
                         else str(bash))
    unique: list[str] = []
    for path in found:
        if path.lower() not in (seen.lower() for seen in unique):
            unique.append(path)
    return unique


def find_bash() -> tuple[str | None, str]:
    """A bash that starts and runs a command, by full path, or None and the
    reason. On Windows a bare "bash" given to subprocess resolves to
    System32's WSL launcher before PATH is searched."""
    if os.name == "nt":
        exec_path = None
        git = shutil.which("git")
        if git:
            try:
                exec_path = subprocess.run([git, "--exec-path"], capture_output=True, text=True,
                                           timeout=15, check=False).stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                exec_path = None
        candidates = windows_bash_candidates(exec_path, os.environ, shutil.which("bash"),
                                             os.path.exists)
    else:
        candidates = [path for path in (shutil.which("bash"),) if path]
    for candidate in candidates:
        if not os.path.exists(candidate):
            continue
        try:
            probe = subprocess.run([candidate, "-c", "printf ok"], capture_output=True,
                                   text=True, timeout=15, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout == "ok":
            return candidate, ""
    tried = ", ".join(candidates) or "nothing found"
    hint = ""
    if os.name == "nt":
        hint = " (install Git for Windows; System32's bash.exe is never used)"
    return None, f"no usable bash: tried {tried}{hint}"


# The bash the shell-script tests run, by full path, or None and why not.
BASH, NO_BASH_REASON = find_bash()


def bash_path(environ: Mapping[str, str]) -> str:
    """PATH with BASH's own folder first. Git Bash's usr/bin holds the
    tools a script runs (sha256sum, sed, mktemp), and a bash started by
    full path from Windows does not put that folder on PATH itself."""
    assert BASH is not None
    return os.pathsep.join([os.path.dirname(BASH), environ.get("PATH", "")])
