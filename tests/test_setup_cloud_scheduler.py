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
from collections.abc import Callable, Mapping
from pathlib import Path, PureWindowsPath

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "setup_cloud_scheduler.sh"
TOKEN = "github_pat_11TESTONLY0000_abcdefghijklmnopqrstuvwxyz0123456789"

GCLOUD = r'''#!/usr/bin/env bash
# Under Git Bash (STUB_NATIVE=1) gcloud is the SDK's bash wrapper, which
# passes its own /c/Users/... path to a native python; with Git Bash's
# path conversion turned off that path stays unconverted and python
# cannot open it.
if [ "${STUB_NATIVE:-0}" = 1 ] \
    && { [ -n "${MSYS_NO_PATHCONV:-}" ] || [ "${MSYS2_ARG_CONV_EXCL:-}" = "*" ]; }; then
  sdk='C:\\c\\Users\\owner\\AppData\\Local\\Google\\Cloud SDK\\google-cloud-sdk'
  echo "c:\\python312\\python.exe: can't open file '$sdk\\lib\\gcloud.py':" \
    "[Errno 2] No such file or directory" >&2
  exit 2
fi
# A native Windows program (STUB_NATIVE=1) can open only the mixed paths
# the stand-in cygpath makes (W:/...), not Git Bash's /tmp/... paths.
native_open() {
  case $1 in
    W:/*) printf '%s\n' "${1#W:}" ;;
    *) if [ "${STUB_NATIVE:-0}" = 1 ]; then return 1; fi; printf '%s\n' "$1" ;;
  esac
}
printf '%s\n' "$*" >> "$STUB_LOG/gcloud"
printf '%s|%s|%s\n' "${CLOUDSDK_CORE_DISABLE_FILE_LOGGING:-unset}" \
  "${CLOUDSDK_CORE_VERBOSITY:-unset}" "${CLOUDSDK_CORE_LOG_HTTP:-unset}" >> "$STUB_LOG/gcloud-env"
for arg in "$@"; do
  case $arg in
    --flags-file=*)
      flags=$(native_open "${arg#--flags-file=}") \
        || { echo "ERROR: (gcloud) Unable to read file [${arg#--flags-file=}]" >&2; exit 1; }
      n=$(ls "$STUB_LOG" | grep -c '^flags-' || true)
      cp "$flags" "$STUB_LOG/flags-$n.yaml"
      body=$(sed -n "s/^--message-body-from-file: '\(.*\)'$/\1/p" "$flags")
      body=$(native_open "$body") || { echo "ERROR: (gcloud) Unable to read file" >&2; exit 1; }
      cp "$body" "$STUB_LOG/body-$n.json"
      ;;
  esac
done
case "$*" in
  "config get-value project")
    if [ "${STUB_PROJECT_FAIL:-0}" = 1 ]; then
      echo "ERROR: (gcloud.config.get-value) Unable to read the configuration" >&2; exit 1
    fi
    echo "${STUB_PROJECT:-}" ;;
  "services list"*) [ "${STUB_API_ENABLED:-1}" = 1 ] && echo cloudscheduler.googleapis.com ;;
  "scheduler jobs describe"*"value(name)"*) [ "${STUB_JOB_EXISTS:-0}" = 1 ] || exit 1; echo name ;;
  "scheduler jobs describe"*"value(state)"*) echo ENABLED ;;
  "scheduler jobs describe"*"value(schedule)"*) echo "7 10 * * *" ;;
  "scheduler jobs describe"*"value(timeZone)"*) echo Etc/UTC ;;
  "scheduler jobs describe"*"value(scheduleTime)"*) echo 2026-12-05T10:07:00Z ;;
  "scheduler jobs describe"*"value(lastAttemptTime)"*)
    # Successive reads walk STUB_ATTEMPT_TIMES ("-" is no attempt yet),
    # repeating the last; by default an earlier attempt, then the new one.
    read -r -a times <<< "${STUB_ATTEMPT_TIMES:-2026-12-04T12:00:00Z 2026-12-05T21:58:44Z}"
    n=$(cat "$STUB_LOG/attempt-reads" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$STUB_LOG/attempt-reads"
    i=$(( n < ${#times[@]} ? n : ${#times[@]} - 1 ))
    t=${times[$i]}; [ "$t" = - ] && t=
    printf '%s\n' "$t" > "$STUB_LOG/attempt-shown"
    echo "$t" ;;
  "scheduler jobs describe"*"value(status.code)"*)
    # Until the new attempt has been seen, the job reports -1, as the
    # owner's run did when the status was read too early.
    read -r -a times <<< "${STUB_ATTEMPT_TIMES:-2026-12-04T12:00:00Z 2026-12-05T21:58:44Z}"
    last=${times[${#times[@]}-1]}
    if [ "$(cat "$STUB_LOG/attempt-shown" 2>/dev/null)" = "$last" ] && [ "$last" != - ]; then
      echo "${STUB_STATUS_CODE:-}"
    else
      echo -1
    fi ;;
  "scheduler jobs describe"*) echo "" ;;
esac
exit 0
'''

CURL = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG/curl"
# A native Windows program (STUB_NATIVE=1) can open only the mixed paths
# the stand-in cygpath makes (W:/...), not Git Bash's /tmp/... paths.
native_open() {
  case $1 in
    W:/*) printf '%s\n' "${1#W:}" ;;
    *) if [ "${STUB_NATIVE:-0}" = 1 ]; then return 1; fi; printf '%s\n' "$1" ;;
  esac
}
case "$*" in
  *raw.githubusercontent.com*)
    [ "${STUB_RAW_FAIL:-0}" = 1 ] && exit 22
    out=/dev/stdout; prev=
    for arg in "$@"; do [ "$prev" = -o ] && out=$arg; prev=$arg; done
    if [ "$out" != /dev/stdout ]; then
      out=$(native_open "$out") \
        || { echo "curl: (23) Failure writing output to destination" >&2; exit 23; }
    fi
    {
      printf 'on:\n  workflow_dispatch:\n    inputs:\n'
      [ "${STUB_NO_TRIGGER_INPUT:-0}" = 1 ] || printf '      trigger:\n        default: manual\n'
    } > "$out"
    exit 0 ;;
esac
if [ -n "${STUB_API_CURL_FAIL:-}" ]; then
  echo "curl: (${STUB_API_CURL_FAIL}) Failed to connect to api.github.com port 443" >&2
  exit "$STUB_API_CURL_FAIL"
fi
prev=
for arg in "$@"; do
  if [ "$prev" = -H ] && [ "${arg#@}" != "$arg" ]; then
    file=$(native_open "${arg#@}") \
      || { echo "curl: option -H: error encountered when reading a file" >&2; exit 26; }
    cat "$file" >> "$STUB_LOG/curl-header-files"
  fi
  prev=$arg
done
printf '%s' "${STUB_HTTP_STATUS:-200}"
'''


SLEEP = '#!/bin/sh\necho "$*" >> "$STUB_LOG/sleep"\n'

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


BASH, NO_BASH_REASON = find_bash()


def write_stand_in(path: Path, text: str) -> None:
    """LF line endings on every platform: Python would write CRLF on
    Windows, and bash reads the CR as part of each line."""
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@pytest.fixture
def stubs(tmp_path: Path) -> dict[str, str]:
    if BASH is None:
        pytest.skip(NO_BASH_REASON)
    bin_dir = tmp_path / "bin"
    log = tmp_path / "log"
    bin_dir.mkdir()
    log.mkdir()
    for name, text in (("gcloud", GCLOUD), ("curl", CURL), ("sleep", SLEEP)):
        write_stand_in(bin_dir / name, text)
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUB_")}
    env.update(PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB_LOG=str(log),
               STUB_PROJECT="knot-shore", TMPDIR=str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    return env


def run(env: dict[str, str], *args: str, token: str = TOKEN,
        **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(BASH), str(SCRIPT), *args], input=token + "\n", text=True,
                          capture_output=True, env={**env, **extra}, check=False, timeout=120)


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
    assert "api.github.com" not in log(stubs, "curl")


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


def test_gcloud_never_writes_a_log_file_nor_debug_output(stubs: dict[str, str]) -> None:
    """gcloud logs every argument, the flags file's headers included, to
    its log folder unless file logging is off; a debug verbosity or HTTP
    logging from the owner's configuration would print them too."""
    assert run(stubs, "--run-now", STUB_JOB_EXISTS="1").returncode == 0
    lines = log(stubs, "gcloud-env").splitlines()
    assert len(lines) == len(log(stubs, "gcloud").splitlines()) > 0
    assert set(lines) == {"1|warning|false"}


def test_a_shell_trace_does_not_print_the_token(stubs: dict[str, str]) -> None:
    done = subprocess.run([str(BASH), "-x", str(SCRIPT)], input=TOKEN + "\n", text=True,
                          capture_output=True, env=stubs, check=False, timeout=120)
    assert done.returncode == 0, done.stderr
    assert TOKEN not in done.stdout + done.stderr


def test_the_flags_file_is_private_and_removed_when_gcloud_fails(
    stubs: dict[str, str], tmp_path: Path
) -> None:
    failing = Path(stubs["PATH"].split(os.pathsep)[0]) / "gcloud"
    text = failing.read_text(encoding="utf-8").replace(
        'case "$*" in', 'case "$*" in\n  "scheduler jobs create"*) '
        'stat -c %a "${flags%/*}" > "$STUB_LOG/dir-mode"; '
        'stat -c %a "$flags" > "$STUB_LOG/file-mode"; exit 1 ;;', 1)
    write_stand_in(failing, text)
    done = run(stubs)
    assert done.returncode != 0
    assert log(stubs, "dir-mode").strip() == "700"
    assert log(stubs, "file-mode").strip() == "600"
    assert list(Path(stubs["TMPDIR"]).iterdir()) == []


def test_a_workflow_on_main_without_the_trigger_input_stops_the_setup(
    stubs: dict[str, str]
) -> None:
    done = run(stubs, STUB_NO_TRIGGER_INPUT="1")
    assert done.returncode == 1
    assert "no trigger input" in done.stderr and "main" in done.stderr
    assert "create http" not in log(stubs, "gcloud")
    raw = [c for c in log(stubs, "curl").splitlines() if "raw.githubusercontent.com" in c]
    assert raw and all("auth-header" not in c for c in raw)


def test_an_unreadable_workflow_on_main_is_a_warning(stubs: dict[str, str]) -> None:
    done = run(stubs, STUB_RAW_FAIL="1")
    assert done.returncode == 0, done.stderr
    assert "could not read the workflow on main" in done.stderr


def test_run_now_fails_when_the_attempt_failed(stubs: dict[str, str]) -> None:
    done = run(stubs, "--run-now", STUB_STATUS_CODE="3")
    assert done.returncode == 1
    assert "the attempt failed (code 3)" in done.stderr


def sleeps(env: dict[str, str]) -> list[int]:
    return [int(x) for x in log(env, "sleep").split()]


def test_run_now_waits_for_the_attempt_before_judging_it(stubs: dict[str, str]) -> None:
    """The owner's run: the status was read before Cloud Scheduler made
    the attempt and showed -1, although GitHub accepted the dispatch."""
    done = run(stubs, "--run-now",
               STUB_ATTEMPT_TIMES="- - - 2026-12-05T21:58:44Z")
    assert done.returncode == 0, done.stderr
    assert "Last attempt: 2026-12-05T21:58:44Z, accepted" in done.stdout
    assert "code -1" not in done.stdout + done.stderr
    assert sleeps(stubs) == [5, 5, 5]


def test_an_earlier_attempt_is_not_taken_for_the_new_one(stubs: dict[str, str]) -> None:
    done = run(stubs, "--run-now", STUB_ATTEMPT_TIMES=(
        "2026-12-04T12:00:00Z 2026-12-04T12:00:00Z 2026-12-04T12:00:00Z "
        "2026-12-05T21:58:44Z"))
    assert done.returncode == 0, done.stderr
    assert "Last attempt: 2026-12-05T21:58:44Z, accepted" in done.stdout


def test_no_attempt_within_the_wait_is_not_called_a_failure(stubs: dict[str, str]) -> None:
    done = run(stubs, "--run-now", STUB_ATTEMPT_TIMES="2026-12-04T12:00:00Z")
    assert done.returncode == 3
    assert "no attempt recorded within 90 s" in done.stderr
    assert "failed" not in done.stdout + done.stderr
    assert sum(sleeps(stubs)) == 90


CYGPATH = r'''#!/usr/bin/env bash
# Git for Windows' cygpath, as far as the script uses it: -m gives a
# mixed path (drive letter, forward slashes) every program can open.
[ "$1" = -m ] || { echo "cygpath stand-in: only -m" >&2; exit 2; }
printf 'W:%s\n' "$2"
'''


@pytest.fixture
def windows(stubs: dict[str, str]) -> dict[str, str]:
    """Git Bash on Windows: cygpath exists, and curl and gcloud are native
    programs that cannot open /tmp/... paths."""
    write_stand_in(Path(stubs["PATH"].split(os.pathsep)[0]) / "cygpath", CYGPATH)
    return {**stubs, "STUB_NATIVE": "1"}


def test_native_programs_get_paths_they_can_open(windows: dict[str, str]) -> None:
    done = run(windows, "--run-now")
    assert done.returncode == 0, done.stderr
    curl = log(windows, "curl")
    assert re.search(r"-o W:/\S+/workflow\.yml ", curl), curl
    assert re.search(r"-H @W:/\S+/auth-header ", curl), curl
    assert "--flags-file=W:/" in log(windows, "gcloud")
    assert "--message-body-from-file: 'W:/" in log(windows, "flags-0.yaml")
    assert log(windows, "curl-header-files") == f"Authorization: Bearer {TOKEN}\n"
    assert TOKEN not in done.stdout + done.stderr
    assert list(Path(windows["TMPDIR"]).iterdir()) == []


def test_without_the_conversion_a_native_curl_fails_as_reported(windows: dict[str, str]) -> None:
    """The stand-ins reproduce the owner's errors when handed /tmp paths."""
    bin_dir = Path(windows["PATH"].split(os.pathsep)[0])
    write_stand_in(bin_dir / "cygpath", "#!/bin/sh\nprintf '%s\\n' \"$2\"\n")
    done = run(windows)
    assert done.returncode == 1
    assert "could not read the workflow on main" in done.stderr
    assert "error encountered when reading a file" in done.stderr


def test_a_failing_project_lookup_says_why_and_suggests_project(stubs: dict[str, str]) -> None:
    done = run(stubs, STUB_PROJECT_FAIL="1")
    assert done.returncode == 1
    assert "Unable to read the configuration" in done.stderr
    assert "--project" in done.stderr
    assert "scheduler jobs" not in log(stubs, "gcloud")


def test_an_unreachable_github_names_curls_exit_code_and_error(stubs: dict[str, str]) -> None:
    done = run(stubs, STUB_API_CURL_FAIL="7")
    assert done.returncode == 1
    assert "could not reach api.github.com" in done.stderr
    assert "exit 7" in done.stderr and "Failed to connect" in done.stderr
    assert TOKEN not in done.stdout + done.stderr


@pytest.mark.parametrize("inherited", [{}, {"MSYS_NO_PATHCONV": "1"},
                                       {"MSYS2_ARG_CONV_EXCL": "*"}])
def test_the_gcloud_wrapper_runs_with_git_bash_path_conversion_on(
    windows: dict[str, str], inherited: dict[str, str]
) -> None:
    """gcloud's bash wrapper needs Git Bash to convert the /c/... path it
    hands to python, so the script must not turn conversion off for it,
    even when the owner's shell already does. The paths the script passes
    itself are converted with cygpath -m, so nothing relies on it."""
    done = run({**windows, **inherited}, "--run-now")
    assert done.returncode == 0, done.stderr
    assert "can't open file" not in done.stderr
    assert "scheduler jobs create http" in log(windows, "gcloud")


def test_the_stand_ins_have_unix_line_endings(stubs: dict[str, str]) -> None:
    for name in ("curl", "gcloud", "sleep"):
        path = Path(stubs["PATH"].split(os.pathsep)[0]) / name
        assert b"\r" not in path.read_bytes(), path


def test_git_bash_is_found_and_system32_bash_is_never_used() -> None:
    environ = {"ProgramFiles": r"C:\Program Files", "SystemRoot": r"C:\Windows",
               "LOCALAPPDATA": r"C:\Users\someone\AppData\Local"}
    found = windows_bash_candidates(
        r"C:/Program Files/Git/mingw64/libexec/git-core", environ,
        r"C:\Windows\System32\bash.exe", lambda _: True)
    assert found == [r"C:\Program Files\Git\usr\bin\bash.exe",
                     r"C:\Users\someone\AppData\Local\Programs\Git\usr\bin\bash.exe"]
    # Git's bin\bash.exe launcher on PATH: its usr\bin\bash.exe instead.
    assert windows_bash_candidates(None, {}, r"D:\Tools\Git\bin\bash.exe",
                                   lambda _: True) == [r"D:\Tools\Git\usr\bin\bash.exe"]
    assert windows_bash_candidates(
        None, {}, r"C:\Users\someone\AppData\Local\Microsoft\WindowsApps\bash.exe",
        lambda _: True) == []
