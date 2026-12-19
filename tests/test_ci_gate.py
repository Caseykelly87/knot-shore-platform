"""The ci workflow: every pull request starts it, its changes job decides
which check workflows run from the files the pull request changes, and
its gate job is the one check main requires."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
from conftest import BASH, NO_BASH_REASON, bash_path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
CALLED = ["bigquery", "byte-identity", "e2e-smoke", "readme-guard", "scripts"]


def ci() -> str:
    return (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")


def triggers(text: str) -> str:
    return text[text.index("\non:\n"):text.index("\npermissions:\n")]


def jobs(text: str) -> list[str]:
    body = text[text.index("\njobs:\n"):]
    return re.findall(r"^  ([\w-]+):$", body, re.MULTILINE)


def run_block(text: str, step: str) -> str:
    start = text.index(f"- name: {step}")
    block = text[text.index("        run: |\n", start) + len("        run: |\n"):]
    end = re.search(r"^(?! {10}| *$)", block, re.MULTILINE)
    return textwrap.dedent(block[:end.start() if end else len(block)])


def test_only_ci_runs_on_pull_requests_and_without_a_path_filter() -> None:
    """A check that a path filter skips never reports, so a ruleset that
    requires it waits for ever. Every pull request check goes through
    ci.yml, whose trigger has no filter but the base branch."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        on = triggers(path.read_text(encoding="utf-8"))
        assert ("pull_request" in on) == (path.name == "ci.yml"), path.name
    assert triggers(ci()).split("\n\n")[0] == "\non:\n  pull_request:\n    branches: [dev, main]"


def test_each_check_workflow_is_called_by_ci_and_keeps_its_own_group() -> None:
    """A called workflow sees the caller's name in github.workflow, so a
    group built from it would let one check cancel another."""
    text = ci()
    for name in CALLED:
        assert f"    uses: ./.github/workflows/{name}.yml\n" in text, name
        called = (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8")
        assert "  workflow_call:\n" in triggers(called), name
        assert f"  group: {name}-${{{{ github.ref }}}}\n" in called, name
    assert "  group: ci-${{ github.ref }}\n" in text


def test_the_gate_always_runs_and_needs_every_other_job() -> None:
    text = ci()
    names = jobs(text)
    assert names[-1] == "gate"
    gate = text[text.index("\n  gate:\n"):]
    assert "    if: always()\n" in gate
    needs = re.search(r"    needs: \[(.*)\]\n", gate)
    assert needs and needs.group(1).split(", ") == names[:-1]


GATE_CASES = [
    ({"changes": "success", "scripts": "skipped"}, 0),
    ({"changes": "success", "scripts": "success"}, 0),
    ({"changes": "success", "scripts": "failure"}, 1),
    ({"changes": "success", "scripts": "cancelled"}, 1),
    ({"changes": "failure", "scripts": "skipped"}, 1),
]


@pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)
@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
@pytest.mark.parametrize(("results", "status"), GATE_CASES)
def test_the_gate_fails_only_on_a_failed_or_cancelled_job(
        results: dict[str, str], status: int) -> None:
    script = run_block(ci(), "Fail if a job failed or was cancelled")
    needs = json.dumps({job: {"result": result, "outputs": {}} for job, result in results.items()})
    assert BASH is not None
    done = subprocess.run([BASH, "-eo", "pipefail", "-c", script], capture_output=True, text=True,
                          env={**os.environ, "PATH": bash_path(os.environ), "RESULTS": needs},
                          check=False)
    assert done.returncode == status, done.stdout + done.stderr


CHANGE_CASES = [
    (["README.md"], {"smoke": False, "bigquery": False, "scripts": False}),
    (["docs/runbook.md", "CHANGELOG.md"], {"smoke": False, "bigquery": False, "scripts": False}),
    (["services/api"], {"smoke": True, "bigquery": False, "scripts": False}),
    (["compose.yml"], {"smoke": True, "bigquery": False, "scripts": False}),
    (["scripts/daily_job.py"], {"smoke": True, "bigquery": False, "scripts": True}),
    (["scripts/export_bigquery.py"], {"smoke": True, "bigquery": True, "scripts": True}),
    (["bigquery/models/a.sql"], {"smoke": True, "bigquery": True, "scripts": False}),
    (["requirements-bigquery-ci.txt"], {"smoke": True, "bigquery": True, "scripts": False}),
    ([".github/workflows/e2e-smoke.yml"], {"smoke": True, "bigquery": False, "scripts": True}),
    ([".github/workflows/ci.yml"], {"smoke": True, "bigquery": True, "scripts": True}),
    (["docs/a.md", "tests/test_x.py"], {"smoke": True, "bigquery": False, "scripts": True}),
]


@pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)
@pytest.mark.parametrize(("paths", "expected"), CHANGE_CASES)
def test_the_changes_job_runs_each_check_only_for_its_own_files(
        tmp_path: Path, paths: list[str], expected: dict[str, bool]) -> None:
    """The job diffs the merge commit against its first parent; here a
    commit that changes the paths stands for the merge commit."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
           "-c", "commit.gpgsign=false", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    (tmp_path / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    for name in paths:
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("changed\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)

    script = run_block(ci(), "List the changed files")
    assert BASH is not None
    subprocess.run([BASH, "-eo", "pipefail", "-c", script], cwd=tmp_path, check=True,
                   capture_output=True, text=True,
                   env={**os.environ, "PATH": bash_path(os.environ), "GITHUB_OUTPUT": "out.txt"})
    out = dict(line.split("=", 1)
               for line in (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines())
    assert out == {key: str(value).lower() for key, value in expected.items()}
