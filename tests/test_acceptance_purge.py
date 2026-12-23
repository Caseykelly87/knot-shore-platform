"""The purge check in scripts/acceptance.sh, run on its own. purge-demos
prints "1 user left with no workspace" to standard output and its
"CLERK_SECRET_KEY is not set" warning to standard error, and the script
reads both through one pipe, so the two lines arrive in either order.
The check must pass with both lines present in any order and fail when
either is missing."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from conftest import BASH, NO_BASH_REASON

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "acceptance.sh"
pytestmark = pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)

LEFT = "purge-demos: expired demo workspaces deleted; 1 user left with no workspace"
SKIPPED = ("purge-demos: warning: CLERK_SECRET_KEY is not set, "
           "so the 1 user were not deleted at Clerk")
START = 'fail "purge-demos failed after the demo expired"'


def purge_check() -> str:
    """The case statement that follows the purge of the expired demo."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    first = next(n for n, line in enumerate(lines) if START in line) + 1
    last = next(n for n in range(first, len(lines)) if lines[n].strip() == "esac")
    assert lines[first].strip() == "case $out in"
    return "\n".join(lines[first:last + 1])


def run(*output: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    command = ('fail() { echo "FAIL: $*"; exit 1; }\nout=$1\n'
               + purge_check() + "\necho passed\n")
    return subprocess.run([BASH, "-c", command, "bash", "\n".join(output)],
                          capture_output=True, text=True, check=False)


def test_the_count_before_the_warning_passes() -> None:
    result = run(LEFT, SKIPPED)
    assert result.returncode == 0, result.stdout
    assert result.stdout.endswith("passed\n")


def test_the_warning_before_the_count_passes() -> None:
    result = run(SKIPPED, LEFT)
    assert result.returncode == 0, result.stdout
    assert result.stdout.endswith("passed\n")


@pytest.mark.parametrize("output", [(LEFT,), (SKIPPED,), ()])
def test_a_missing_line_fails(output: tuple[str, ...]) -> None:
    result = run(*output)
    assert result.returncode == 1
    assert "FAIL: purge-demos: expected one user left" in result.stdout
