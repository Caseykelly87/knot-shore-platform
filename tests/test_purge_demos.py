"""The daily job's purge of expired triage demos (decision 0019): the
database deletes the demo workspaces that have expired and names the users
left with no workspace; each of them is then deleted at Clerk. Nothing
here may fail the run over Clerk, and nothing may print the secret key or
a user id. The database and Clerk are replaced in these tests."""

from __future__ import annotations

import argparse
import email.message
import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import daily_job
import pytest

SECRET = "sk_test_not_a_real_key_0123456789"
USERS = ["user_2demoAAA", "user_2demoBBB", "user_2demoCCC"]


class FakeDatabase:
    def __init__(self, users: list[str], *, present: bool = True) -> None:
        self.users = users
        self.present = present
        self.calls: list[tuple[str, bool]] = []

    def __call__(self, sql: str, params: dict[str, object] | None = None, *,
                 write: bool = False) -> list[dict[str, object]]:
        self.calls.append((sql, write))
        if sql == daily_job.PURGE_PRESENT_SQL:
            return [{"present": self.present}]
        if sql == daily_job.PURGE_SQL:
            return [{"user_id": u} for u in self.users]
        raise AssertionError(f"unexpected query: {sql}")


GENERATED = {"username": "demo_0123456789abcdef", "external_accounts": [],
             "email_addresses": [], "phone_numbers": []}


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None


class FakeClerk:
    """Answers each DELETE with the next status for that user id (the last
    one repeats); 0 means no answer. A GET answers the next status in
    ``lookups`` (200 unless given), with the account in ``accounts`` (a
    generated demo account unless given)."""

    def __init__(self, answers: dict[str, list[int]] | None = None,
                 default: int = 200, *, accounts: dict[str, dict] | None = None,
                 lookups: dict[str, list[int]] | None = None) -> None:
        self.answers = answers or {}
        self.default = default
        self.accounts = accounts or {}
        self.lookups = lookups or {}
        self.requests: list[urllib.request.Request] = []

    @property
    def deletes(self) -> list[urllib.request.Request]:
        return [r for r in self.requests if r.get_method() == "DELETE"]

    def __call__(self, request: urllib.request.Request, timeout: float = 0) -> FakeResponse:
        self.requests.append(request)
        user = request.full_url.rsplit("/", 1)[1]
        lookup = request.get_method() == "GET"
        queue = self.lookups.get(user, [200]) if lookup else self.answers.get(user, [self.default])
        status = queue.pop(0) if len(queue) > 1 else queue[0]
        if lookup and status == 200:
            return FakeResponse(200, json.dumps(self.accounts.get(user, GENERATED)).encode())
        if status == 0:
            raise urllib.error.URLError("connection refused")
        if status >= 400:
            headers = email.message.Message()
            raise urllib.error.HTTPError(request.full_url, status, "error", headers,
                                         io.BytesIO(b'{"errors": [{"meta": "user_2demo"}]}'))
        return FakeResponse(status)


@pytest.fixture
def output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    monkeypatch.setattr(daily_job.time, "sleep", lambda _: None)
    return path


def outputs(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())


def run(monkeypatch: pytest.MonkeyPatch, database: FakeDatabase, clerk: FakeClerk,
        secret: str | None = SECRET) -> int:
    monkeypatch.setattr(daily_job, "_query", database)
    monkeypatch.setattr(daily_job.urllib.request, "urlopen", clerk)
    if secret is None:
        monkeypatch.delenv("CLERK_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("CLERK_SECRET_KEY", secret)
    return daily_job.main(["purge-demos"])


def nothing_private(captured: Any) -> None:
    text = captured.out + captured.err
    assert SECRET not in text
    assert "user_2demo" not in text


def test_a_database_without_the_triage_schema_is_skipped_with_a_note(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = FakeDatabase(USERS, present=False)
    clerk = FakeClerk()
    assert run(monkeypatch, database, clerk) == 0
    assert [sql for sql, _ in database.calls] == [daily_job.PURGE_PRESENT_SQL]
    assert clerk.requests == []
    assert "no triage schema yet" in capsys.readouterr().out
    assert outputs(output) == {"purge_status": "no-schema", "purged_users": "0"}


def test_the_purge_runs_as_a_write_and_each_user_is_deleted_at_clerk(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = FakeDatabase(list(USERS))
    clerk = FakeClerk()
    assert run(monkeypatch, database, clerk) == 0
    assert (daily_job.PURGE_SQL, True) in database.calls
    assert "triage.purge_expired_demos()" in daily_job.PURGE_SQL
    assert [(r.get_method(), r.full_url) for r in clerk.requests] == [
        (method, f"https://api.clerk.com/v1/users/{u}") for u in USERS
        for method in ("GET", "DELETE")
    ]
    for request in clerk.requests:
        assert request.get_header("Authorization") == f"Bearer {SECRET}"
    captured = capsys.readouterr()
    nothing_private(captured)
    assert "3 users left with no workspace" in captured.out
    assert "deleted 3 of 3 at Clerk" in captured.out
    assert outputs(output) == {"purge_status": "purged", "purged_users": "3",
                               "clerk_deleted": "3", "clerk_failed": "0", "clerk_kept": "0"}


def test_with_nobody_to_delete_clerk_is_not_called(
    monkeypatch: pytest.MonkeyPatch, output: Path
) -> None:
    clerk = FakeClerk()
    assert run(monkeypatch, FakeDatabase([]), clerk) == 0
    assert clerk.requests == []
    assert outputs(output)["purged_users"] == "0"


def test_without_the_secret_the_rows_are_purged_and_clerk_is_skipped_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = FakeDatabase(list(USERS))
    clerk = FakeClerk()
    assert run(monkeypatch, database, clerk, secret=None) == 0
    assert (daily_job.PURGE_SQL, True) in database.calls
    assert clerk.requests == []
    captured = capsys.readouterr()
    nothing_private(captured)
    assert "CLERK_SECRET_KEY is not set" in captured.err
    assert outputs(output)["purge_status"] == "clerk-skipped"


def test_a_user_already_gone_at_clerk_counts_as_deleted(
    monkeypatch: pytest.MonkeyPatch, output: Path
) -> None:
    clerk = FakeClerk({USERS[0]: [404]})
    assert run(monkeypatch, FakeDatabase(list(USERS)), clerk) == 0
    assert outputs(output)["clerk_deleted"] == "3"


def test_no_answer_429_and_5xx_are_tried_again(
    monkeypatch: pytest.MonkeyPatch, output: Path
) -> None:
    clerk = FakeClerk({USERS[0]: [0, 200], USERS[1]: [429, 503, 200]})
    assert run(monkeypatch, FakeDatabase(list(USERS)), clerk) == 0
    assert len(clerk.deletes) == 2 + 3 + 1
    assert outputs(output)["clerk_deleted"] == "3"


def test_clerk_errors_are_a_warning_that_counts_them_and_never_a_failure(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clerk = FakeClerk({USERS[0]: [500], USERS[1]: [401], USERS[2]: [0]})
    assert run(monkeypatch, FakeDatabase(list(USERS)), clerk) == 0
    # A 401 is not tried again; no answer and a 5xx are, three times each.
    assert len(clerk.deletes) == 3 + 1 + 3
    captured = capsys.readouterr()
    nothing_private(captured)
    assert "3 of 3 could not be deleted at Clerk" in captured.err
    assert "1 x HTTP 401, 1 x HTTP 500, 1 x no answer" in captured.err
    assert outputs(output) == {"purge_status": "clerk-failed", "purged_users": "3",
                               "clerk_deleted": "0", "clerk_failed": "3", "clerk_kept": "0"}


def test_a_value_that_is_not_a_user_id_never_reaches_a_url(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clerk = FakeClerk()
    assert run(monkeypatch, FakeDatabase(["../sessions", USERS[0]]), clerk) == 0
    assert {r.full_url for r in clerk.requests} == {
        f"https://api.clerk.com/v1/users/{USERS[0]}"
    }
    assert "1 x not a user id" in capsys.readouterr().err
    assert outputs(output)["clerk_failed"] == "1"


def test_a_database_error_fails_the_command_without_naming_the_database(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(sql: str, params: dict[str, object] | None = None, *,
               write: bool = False) -> list[dict[str, object]]:
        raise daily_job.JobError("database query failed (OperationalError)")

    clerk = FakeClerk()
    monkeypatch.setattr(daily_job, "_query", broken)
    monkeypatch.setattr(daily_job.urllib.request, "urlopen", clerk)
    assert daily_job.cmd_purge_demos is daily_job.COMMANDS["purge-demos"]
    assert daily_job.main(["purge-demos"]) == daily_job.EXIT_FAILED
    assert clerk.requests == []
    assert "OperationalError" in capsys.readouterr().err


def test_the_outcome_counts_only_success_and_404_as_deleted() -> None:
    assert daily_job.clerk_outcome([200, 204, 404, 500, 0, 0]) == (
        3, 3, "1 x HTTP 500, 2 x no answer"
    )
    assert daily_job.clerk_outcome([]) == (0, 0, "")


def test_the_command_takes_no_arguments() -> None:
    args = daily_job.build_parser().parse_args(["purge-demos"])
    assert args == argparse.Namespace(command="purge-demos")


GITHUB_USER = {"username": "casey", "external_accounts": [{"provider": "oauth_github"}],
               "email_addresses": [{"email_address": "x@example.test"}], "phone_numbers": []}


def test_only_accounts_the_demo_sign_up_made_are_deleted(
    monkeypatch: pytest.MonkeyPatch, output: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo_shaped_github = {**GENERATED, "external_accounts": [{"provider": "oauth_github"}]}
    clerk = FakeClerk(accounts={USERS[0]: GITHUB_USER, USERS[1]: demo_shaped_github})
    assert run(monkeypatch, FakeDatabase(list(USERS)), clerk) == 0
    assert [r.full_url.rsplit("/", 1)[1] for r in clerk.deletes] == [USERS[2]]
    captured = capsys.readouterr()
    nothing_private(captured)
    assert "kept 2 accounts the demo sign-up did not make" in captured.out
    assert outputs(output) == {"purge_status": "purged", "purged_users": "3",
                               "clerk_deleted": "1", "clerk_failed": "0", "clerk_kept": "2"}


def test_a_lookup_that_fails_deletes_nothing_and_counts_as_failed(
    monkeypatch: pytest.MonkeyPatch, output: Path
) -> None:
    clerk = FakeClerk(lookups={USERS[0]: [500], USERS[1]: [404]})
    assert run(monkeypatch, FakeDatabase(list(USERS)), clerk) == 0
    assert [r.full_url.rsplit("/", 1)[1] for r in clerk.deletes] == [USERS[2]]
    assert outputs(output)["clerk_deleted"] == "2"
    assert outputs(output)["clerk_failed"] == "1"


@pytest.mark.parametrize("user", [
    GENERATED,
    {**GENERATED, "username": "demo_0123456789abcdef\n"},
    {**GENERATED, "username": "demo_0123456789ABCDEF"},
    {**GENERATED, "username": "demo_0123"},
    {**GENERATED, "email_addresses": [{"email_address": "x@example.test"}]},
    {**GENERATED, "phone_numbers": [{"phone_number": "+15555550100"}]},
    {**GENERATED, "external_accounts": [{"provider": "oauth_github"}]},
    {k: v for k, v in GENERATED.items() if k != "phone_numbers"},
    GITHUB_USER,
    None,
])
def test_a_generated_demo_account_is_recognised_exactly(user: object) -> None:
    assert daily_job.is_generated_demo_account(user) is (user is GENERATED)


def test_a_user_id_with_a_trailing_newline_never_reaches_a_url(
    monkeypatch: pytest.MonkeyPatch, output: Path
) -> None:
    clerk = FakeClerk()
    assert run(monkeypatch, FakeDatabase(["user_2demoAAA\n"]), clerk) == 0
    assert clerk.requests == []
    assert outputs(output)["clerk_failed"] == "1"
