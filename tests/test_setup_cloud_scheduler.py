"""scripts/setup_cloud_scheduler.sh against stand-ins for gcloud, curl and
sleep that record what they were asked. The script must create the job
when it is missing and update it in place when it exists, send GitHub's
dispatch request with the cloud-scheduler trigger, keep the token out of
every command line and every line it prints, and leave no file behind."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "setup_cloud_scheduler.sh"
TOKEN = "github_pat_11TESTONLY0000_abcdefghijklmnopqrstuvwxyz0123456789"

GCLOUD = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG/gcloud"
for arg in "$@"; do
  case $arg in
    --flags-file=*)
      flags=${arg#--flags-file=}
      n=$(ls "$STUB_LOG" | grep -c '^flags-' || true)
      cp "$flags" "$STUB_LOG/flags-$n.yaml"
      body=$(sed -n "s/^--message-body-from-file: '\(.*\)'$/\1/p" "$flags")
      cp "$body" "$STUB_LOG/body-$n.json"
      ;;
  esac
done
case "$*" in
  "config get-value project") echo "${STUB_PROJECT:-}" ;;
  "services list"*) [ "${STUB_API_ENABLED:-1}" = 1 ] && echo cloudscheduler.googleapis.com ;;
  "scheduler jobs describe"*"value(name)"*) [ "${STUB_JOB_EXISTS:-0}" = 1 ] || exit 1; echo name ;;
  "scheduler jobs describe"*"value(state)"*) echo ENABLED ;;
  "scheduler jobs describe"*"value(schedule)"*) echo "7 10 * * *" ;;
  "scheduler jobs describe"*"value(timeZone)"*) echo Etc/UTC ;;
  "scheduler jobs describe"*"value(scheduleTime)"*) echo 2026-12-05T10:07:00Z ;;
  "scheduler jobs describe"*"value(lastAttemptTime)"*) echo 2026-12-04T12:00:00Z ;;
  "scheduler jobs describe"*) echo "" ;;
esac
exit 0
'''

CURL = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG/curl"
prev=
for arg in "$@"; do
  if [ "$prev" = -H ] && [ "${arg#@}" != "$arg" ]; then
    cat "${arg#@}" >> "$STUB_LOG/curl-header-files"
  fi
  prev=$arg
done
printf '%s' "${STUB_HTTP_STATUS:-200}"
'''


@pytest.fixture
def stubs(tmp_path: Path) -> dict[str, str]:
    if shutil.which("bash") is None:
        pytest.skip("bash is not available")
    bin_dir = tmp_path / "bin"
    log = tmp_path / "log"
    bin_dir.mkdir()
    log.mkdir()
    for name, text in (("gcloud", GCLOUD), ("curl", CURL), ("sleep", "#!/bin/sh\nexit 0\n")):
        path = bin_dir / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUB_")}
    env.update(PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB_LOG=str(log),
               STUB_PROJECT="knot-shore", TMPDIR=str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    return env


def run(env: dict[str, str], *args: str, token: str = TOKEN,
        **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *args], input=token + "\n", text=True,
                          capture_output=True, env={**env, **extra}, check=False)


def log(env: dict[str, str], name: str) -> str:
    path = Path(env["STUB_LOG"]) / name
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_missing_job_is_created_with_the_dispatch_request(stubs: dict[str, str]) -> None:
    done = run(stubs)
    assert done.returncode == 0, done.stderr
    calls = log(stubs, "gcloud")
    assert "scheduler jobs create http daily-pipeline-dispatch --flags-file=" in calls
    assert "update http" not in calls
    flags = log(stubs, "flags-0.yaml")
    assert '--schedule: "7 10 * * *"' in flags
    assert "--time-zone: Etc/UTC" in flags
    assert "--location: us-central1" in flags
    assert ("--uri: https://api.github.com/repos/Caseykelly87/knot-shore-platform/"
            "actions/workflows/daily-pipeline.yml/dispatches") in flags
    assert "--max-retry-attempts: 5" in flags and "--attempt-deadline: 60s" in flags
    headers = flags.split("--headers:\n", 1)[1]
    assert "  Accept: application/vnd.github+json" in headers
    assert '  X-GitHub-Api-Version: "2022-11-28"' in headers
    assert "  Content-Type: application/json" in headers
    assert f"  Authorization: Bearer {TOKEN}" in headers
    assert json.loads(log(stubs, "body-0.json")) == {
        "ref": "main", "inputs": {"trigger": "cloud-scheduler"}}
    assert "Next run: 2026-12-05T10:07:00Z" in done.stdout
    assert "Job: ENABLED" in done.stdout


def test_an_existing_job_is_updated_in_place(stubs: dict[str, str]) -> None:
    done = run(stubs, STUB_JOB_EXISTS="1")
    assert done.returncode == 0, done.stderr
    calls = log(stubs, "gcloud")
    assert "scheduler jobs update http daily-pipeline-dispatch --flags-file=" in calls
    assert "create http" not in calls
    assert "--update-headers:\n" in log(stubs, "flags-0.yaml")


def test_the_token_is_never_printed_nor_on_a_command_line(stubs: dict[str, str]) -> None:
    done = run(stubs, "--run-now")
    assert done.returncode == 0, done.stderr
    assert TOKEN not in done.stdout + done.stderr
    assert TOKEN not in log(stubs, "gcloud") + log(stubs, "curl")
    assert log(stubs, "curl-header-files") == f"Authorization: Bearer {TOKEN}\n"
    for line in log(stubs, "gcloud").splitlines():
        if line.startswith(("scheduler jobs create", "scheduler jobs update")):
            assert line.endswith("--format=none")
        if line.startswith("scheduler jobs describe"):
            assert re.search(r"--format=value\(", line), line


def test_no_file_is_left_behind(stubs: dict[str, str]) -> None:
    assert run(stubs).returncode == 0
    assert list(Path(stubs["TMPDIR"]).iterdir()) == []


def test_the_api_is_enabled_when_it_is_off(stubs: dict[str, str]) -> None:
    assert run(stubs, STUB_API_ENABLED="0").returncode == 0
    assert "services enable cloudscheduler.googleapis.com --project knot-shore" in log(
        stubs, "gcloud")


def test_run_now_runs_the_job_once(stubs: dict[str, str]) -> None:
    done = run(stubs, "--run-now")
    assert done.returncode == 0, done.stderr
    runs = [c for c in log(stubs, "gcloud").splitlines() if c.startswith("scheduler jobs run")]
    assert runs == ["scheduler jobs run daily-pipeline-dispatch --location us-central1 "
                    "--project knot-shore"]
    assert "event workflow_dispatch" in done.stdout


def test_without_run_now_the_job_is_not_run(stubs: dict[str, str]) -> None:
    assert run(stubs).returncode == 0
    assert "scheduler jobs run" not in log(stubs, "gcloud")


@pytest.mark.parametrize(
    ("token", "message"),
    [("", "no token entered"), ("ghp_classictoken", "expected a fine-grained token"),
     ("github_pat_abc: x", "characters a GitHub token does not have")],
)
def test_a_wrong_token_stops_before_anything_changes(
    stubs: dict[str, str], token: str, message: str
) -> None:
    done = run(stubs, token=token)
    assert done.returncode == 1
    assert message in done.stderr
    assert "scheduler jobs" not in log(stubs, "gcloud")
    assert log(stubs, "curl") == ""


@pytest.mark.parametrize(("status", "message"),
                         [("401", "refused the token"), ("404", "cannot see")])
def test_a_token_github_refuses_stops_before_the_job_changes(
    stubs: dict[str, str], status: str, message: str
) -> None:
    done = run(stubs, STUB_HTTP_STATUS=status)
    assert done.returncode == 1
    assert message in done.stderr
    assert "create http" not in log(stubs, "gcloud")


def test_without_a_project_it_stops(stubs: dict[str, str]) -> None:
    done = run(stubs, STUB_PROJECT="")
    assert done.returncode == 1
    assert "no project" in done.stderr


def test_the_project_and_region_can_be_given(stubs: dict[str, str]) -> None:
    assert run(stubs, "--project", "other", "--location", "us-east1").returncode == 0
    flags = log(stubs, "flags-0.yaml")
    assert "--project: other" in flags and "--location: us-east1" in flags
