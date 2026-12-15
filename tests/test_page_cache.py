"""scripts/page_cache.sh against a stand-in curl that answers a script of
x-nextjs-cache values, one per request, and a stand-in sleep that only
records its pauses. The acceptance script calls page_cache_hit for each
page right after rendering it, so a HIT must be waited for, with a pause
between requests and a bounded number of them, and nothing but HIT may
pass."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from conftest import BASH, NO_BASH_REASON, bash_path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "page_cache.sh"
URL = "http://localhost:3000/departments/4"
pytestmark = pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)

# Answers the next value from $STUB_DIR/answers (one per line; "none"
# sends no x-nextjs-cache header, "down" fails as curl does with no
# server), and records each URL it was asked for.
CURL = r'''#!/usr/bin/env bash
for arg in "$@"; do url=$arg; done
printf '%s\n' "$url" >> "$STUB_DIR/curl"
n=$(wc -l < "$STUB_DIR/curl" | tr -d ' ')
answer=$(sed -n "${n}p" "$STUB_DIR/answers")
[ -n "$answer" ] || answer=$(tail -n 1 "$STUB_DIR/answers")
case $answer in
  down) echo "curl: (7) Failed to connect" >&2; exit 7 ;;
  none) printf 'HTTP/1.1 200 OK\r\ncontent-type: text/html\r\n\r\n' ;;
  *) printf 'HTTP/1.1 200 OK\r\nX-NextJS-Cache: %s\r\ncontent-type: text/html\r\n\r\n' "$answer" ;;
esac
'''

SLEEP = r'''#!/usr/bin/env bash
printf '%s\n' "$1" >> "$STUB_DIR/sleep"
'''


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in (("curl", CURL), ("sleep", SLEEP)):
        path = stubs / name
        path.write_text(body, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    environ = {k: v for k, v in os.environ.items()
               if not k.startswith(("STUB_", "PAGE_CACHE_"))}
    environ.update(PATH=str(stubs) + os.pathsep + bash_path(environ),
                   STUB_DIR=str(tmp_path))
    return environ


def run(env: dict[str, str], *answers: str, **extra: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    Path(env["STUB_DIR"], "answers").write_text("\n".join(answers) + "\n", encoding="utf-8")
    command = f'. "{SCRIPT.as_posix()}"; page_cache_hit "$1"'
    return subprocess.run([BASH, "-c", command, "page_cache", URL], text=True,
                          capture_output=True, env={**env, **extra}, check=False, timeout=60)


def lines(env: dict[str, str], name: str) -> list[str]:
    path = Path(env["STUB_DIR"], name)
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_a_hit_on_the_first_request_passes_without_a_pause(env: dict[str, str]) -> None:
    done = run(env, "HIT")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "HIT"
    assert lines(env, "curl") == [URL]
    assert lines(env, "sleep") == []


def test_misses_while_the_page_is_written_are_waited_out(env: dict[str, str]) -> None:
    # The failure on main: Next answered MISS three times in a row. Each
    # later request comes after a pause, and the HIT ends the wait.
    done = run(env, "MISS", "MISS", "MISS", "HIT")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "MISS MISS MISS HIT"
    assert len(lines(env, "curl")) == 4
    assert lines(env, "sleep") == ["0.5", "0.5", "0.5"]


def test_a_page_that_never_hits_fails_after_ten_requests(env: dict[str, str]) -> None:
    done = run(env, "MISS")
    assert done.returncode == 1
    assert done.stdout.strip() == " ".join(["MISS"] * 10)
    assert len(lines(env, "curl")) == 10
    assert lines(env, "sleep") == ["0.5"] * 9


@pytest.mark.parametrize("answer, shown", [("STALE", "STALE"), ("none", "-"), ("down", "error")])
def test_nothing_but_hit_passes(env: dict[str, str], answer: str, shown: str) -> None:
    done = run(env, answer)
    assert done.returncode == 1
    assert done.stdout.strip().split() == [shown] * 10


def test_the_number_of_requests_and_the_pause_can_be_set(env: dict[str, str]) -> None:
    done = run(env, "MISS", PAGE_CACHE_TRIES="3", PAGE_CACHE_PAUSE="2")
    assert done.returncode == 1
    assert done.stdout.strip() == "MISS MISS MISS"
    assert lines(env, "sleep") == ["2", "2"]
