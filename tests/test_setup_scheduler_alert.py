"""scripts/setup_scheduler_alert.sh against a stand-in gcloud that
records what it was asked. The script must create the log-based alert
on failed attempts of the dispatch job, or update the policy of the same
name in place, with the owner's channel, and leave no file behind."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import BASH, NO_BASH_REASON, bash_path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "setup_scheduler_alert.sh"
CHANNEL = "projects/knot-shore/notificationChannels/123"
pytestmark = pytest.mark.skipif(BASH is None, reason=NO_BASH_REASON)

GCLOUD = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG/gcloud"
for arg in "$@"; do
  if [ "$prev" = --policy-from-file ]; then
    n=$(ls "$STUB_LOG" | grep -c '^policy-' || true)
    cp "$arg" "$STUB_LOG/policy-$n.json"
  fi
  prev=$arg
done
case "$*" in
  "config get-value project") echo knot-shore ;;
  "beta monitoring channels create"*) echo projects/knot-shore/notificationChannels/987 ;;
  "monitoring policies list"*) printf '%s' "${STUB_EXISTING:-}" ;;
esac
exit 0
'''


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    stand_in = tmp_path / "gcloud"
    stand_in.write_text(GCLOUD, encoding="utf-8", newline="\n")
    stand_in.chmod(0o755)
    log = tmp_path / "log"
    log.mkdir()
    (tmp_path / "tmp").mkdir()
    environ = {k: v for k, v in os.environ.items() if not k.startswith(("STUB_", "KS_"))}
    environ.update(PATH=bash_path(environ), KS_GCLOUD_BIN=stand_in.as_posix(),
                   KS_CYGPATH_BIN=(tmp_path / "no-cygpath").as_posix(),
                   STUB_LOG=str(log), TMPDIR=str(tmp_path / "tmp"))
    return environ


def run(env: dict[str, str], *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run([BASH, str(SCRIPT), *args], text=True, capture_output=True,
                          env={**env, **extra}, check=False, timeout=60)


def calls(env: dict[str, str]) -> list[str]:
    path = Path(env["STUB_LOG"]) / "gcloud"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def policy(env: dict[str, str]) -> dict:
    return json.loads((Path(env["STUB_LOG"]) / "policy-0.json").read_text(encoding="utf-8"))


def test_a_new_policy_alerts_on_failed_attempts_of_the_dispatch_job(env: dict[str, str]) -> None:
    done = run(env, "--channel", CHANNEL)
    assert done.returncode == 0, done.stderr
    assert any(c.startswith("monitoring policies create --project knot-shore") for c in calls(env))
    got = policy(env)
    assert got["notificationChannels"] == [CHANNEL]
    log_filter = got["conditions"][0]["conditionMatchedLog"]["filter"]
    for part in ('resource.type="cloud_scheduler_job"',
                 'resource.labels.job_id="daily-pipeline-dispatch"',
                 'resource.labels.location="us-central1"', "severity>=ERROR"):
        assert part in log_filter
    # A log-based alert needs a notification rate limit.
    assert got["alertStrategy"]["notificationRateLimit"]["period"] == "3600s"
    assert "runbook" in got["documentation"]["content"]


def test_a_policy_of_the_same_name_is_updated_in_place(env: dict[str, str]) -> None:
    existing = "projects/knot-shore/alertPolicies/42"
    done = run(env, "--channel", CHANNEL, STUB_EXISTING=existing)
    assert done.returncode == 0, done.stderr
    assert any(c.startswith(f"monitoring policies update {existing}") for c in calls(env))
    assert not any("policies create" in c for c in calls(env))


def test_an_email_gets_a_channel_of_its_own_first(env: dict[str, str]) -> None:
    done = run(env, "--email", "owner@example.com", "--project", "knot-shore")
    assert done.returncode == 0, done.stderr
    create = [c for c in calls(env) if c.startswith("beta monitoring channels create")]
    assert create and "email_address=owner@example.com" in create[0]
    assert policy(env)["notificationChannels"] == [
        "projects/knot-shore/notificationChannels/987"]


@pytest.mark.parametrize("args", [
    [],
    ["--email", "owner@example.com", "--channel", CHANNEL],
    ["--email", "not-an-address"],
    ["--channel", 'projects/x/notificationChannels/1"]'],
    ["--channel", CHANNEL, "--location", "us central"],
])
def test_bad_arguments_stop_before_gcloud_runs(env: dict[str, str], args: list[str]) -> None:
    done = run(env, *args)
    assert done.returncode != 0
    assert calls(env) == []


def test_no_file_is_left_behind(env: dict[str, str]) -> None:
    assert run(env, "--channel", CHANNEL).returncode == 0
    assert list(Path(env["TMPDIR"]).iterdir()) == []
