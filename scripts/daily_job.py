#!/usr/bin/env python3
"""The steps of the daily grocery load, shared by the scheduled workflow
(.github/workflows/daily-pipeline.yml) and the compose rehearsal
(docker/daily.Dockerfile, scripts/rehearse_daily_job.sh).

Run it with the ETL's Python environment: it imports SQLAlchemy and the
ETL's ``src.db`` and runs the ETL's commands with the same interpreter.
Every command reads ``DATABASE_URL``. Two more settings locate the code:

``ETL_DIR``
    The economic-data-etl checkout (default: services/etl next to this
    script's repository).
``SIM_PYTHON``
    An interpreter with the simulation engine installed (default:
    ``python3``).
``KS_CHAIN``
    The chain to generate and load: a chain the sim ships, by name
    (``reference-8``, ``knot-shore``), or a folder holding a chain.yaml,
    by path. ``generate`` and ``chain-check`` read it unless ``--chain``
    is given; ``load`` and ``replace`` give the ETL a chain folder's own
    ``detection_rules.yaml`` when it has one.

Commands::

    migrate                                      alembic upgrade head
    chain-check [--chain C]                      stop unless the database holds chain C
    plan [--through D | --start D --end D]       which dates to load (JSON)
    generate [--start D --end D] --output DIR [--chain C]
                                                 run the sim for chain C into a fresh folder;
                                                 without dates, only its dimension files
    trigger --event NAME [--requested NAME]      name what started this run
    load --output DIR --through D [--with-macro] [--trigger NAME]
                                                 run-daily (gap-fill)
    replace --output DIR --start D --end D [--with-macro] [--trigger NAME]
                                                 backfill (re-load a range)
    build-marts --dbt-python PY                  dbt build (incremental) under the ETL's run lock,
                                                 then record its results (warns only)
    status [--run-ids IDS]                       data through, this job's run (the newest of
                                                 IDS, else the newest run), row counts (JSON)
    counts                                       row counts as one line
    clean-day-flags --output DIR --start D --end D         flags on store-days the sim left clean
    warm --api-url URL                           wait for the API's /health
    revalidate --portal-url URL --api-url URL [--through D]
                                                 clear the portal's cached pages, then render
                                                 and check each page in the warm list
    verify --api-url URL --portal-url URL --through D [--run-id N]
                                                 check the API and every page in the warm list
    quiet-check --api-url URL --days N --trigger NAME [--run-id N]
                                                 whether a scheduled run with nothing to load
                                                 may skip the dbt build and the warm-up
    macro-check [--trigger NAME]                 fail after MACRO_FAILURES_TO_FAIL macro
                                                 refresh failures in a row, over every run
                                                 or over a scheduled trigger's own runs
    mark-failed --run-ids IDS --reason TEXT [--trigger NAME]
                                                 leave this job's runs failed
    purge-demos                                  delete expired triage demo workspaces, then
                                                 their users at Clerk (CLERK_SECRET_KEY);
                                                 warns, never fails, on a Clerk error
    redetect --start D --end D [--dry-run] [--trigger NAME]
                                                 detect a loaded range again with the ETL's
                                                 redetect; report the flags per rule before
                                                 and after (the redetect workflow)

Exit codes: 0 success, 1 failure, 3 another grocery load holds the ETL's
run lock (nothing was loaded; not a failure of this run).

The warm list is read from the API at run time (``warm_list``): the five
index and insight pages, then a drilldown for every store in
``/summary/stores`` and every department in ``/summary/departments``.

``load``, ``replace`` and ``mark-failed`` take the run's trigger from
``--trigger`` or ``KS_RUN_TRIGGER`` and hand it to the ETL.

``trigger``, ``chain-check``, ``plan``, ``load``, ``replace``, ``status``, ``revalidate``,
``quiet-check``, ``macro-check``, ``mark-failed``, ``purge-demos`` and ``redetect`` also write their
results as ``key=value`` lines to ``$GITHUB_OUTPUT`` when it is set. No command
prints the database URL, any part of it, the revalidation secret or the
Clerk secret key; database errors are reported by exception type only,
and ``purge-demos`` reports user ids only as a count.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("America/Chicago")
REPO_ROOT = Path(__file__).resolve().parent.parent
ETL_DIR = Path(os.environ.get("ETL_DIR") or REPO_ROOT / "services" / "etl").resolve()
SIM_PYTHON = os.environ.get("SIM_PYTHON") or "python3"
# The sim's realism layer reads only its bundled economic fixture; it
# ignores this setting and logs a warning when it is set. The job removes
# it from the sim's environment so that warning never appears in a run.
SIM_DATABASE_ENV = "KNOT_SHORE_DB_URL"

# The chain is data: the sim reads its stores, their open dates and the
# seed from the chain's file, and the ETL reads the chain from the sim's
# manifest. The job takes the chain's id from this one setting.
CHAIN_ENV = "KS_CHAIN"
# The sim's and the ETL's rule for a chain id (ops.pipeline_runs.chain_id).
CHAIN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# The chain every load wrote before runs recorded their chain (the ETL's
# CANONICAL_CHAIN_ID): the database's first history is the reference chain.
UNRECORDED_CHAIN = "reference-8"


EXIT_FAILED = 1
EXIT_BUSY = 3
HTTP_TIMEOUT_SECONDS = 60


class JobError(Exception):
    """A step failed; the message is safe to print."""


class BusyError(JobError):
    """Another grocery load holds the ETL's run lock."""


def _github_output(values: dict[str, object]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={'' if value is None else value}\n")


def _iso(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from None


def yesterday() -> date:
    """The day before today in America/Chicago: the latest complete business date."""
    return datetime.now(BUSINESS_TIMEZONE).date() - timedelta(days=1)


def _engine(connect_args: dict[str, object] | None = None) -> Any:
    sys.path.insert(0, str(ETL_DIR))
    from sqlalchemy import create_engine  # noqa: PLC0415
    from src.db import database_url_from_env  # noqa: PLC0415

    extra = {"connect_args": connect_args} if connect_args else {}
    try:
        return create_engine(database_url_from_env(), **extra)
    except Exception as exc:  # DatabaseUrlError names only the scheme
        raise JobError(str(exc)) from None


def _query(sql: str, params: dict[str, object] | None = None, *, write: bool = False) -> list:
    from sqlalchemy import text  # noqa: PLC0415
    from sqlalchemy.exc import SQLAlchemyError  # noqa: PLC0415

    engine = _engine()
    try:
        with engine.begin() if write else engine.connect() as conn:
            return list(conn.execute(text(sql), params or {}).mappings())
    except SQLAlchemyError as exc:
        raise JobError(f"database query failed ({type(exc).__name__})") from None
    finally:
        engine.dispose()


def _etl(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``python -m <args>`` in the ETL checkout with this interpreter
    (and ``env`` in place of this process's environment, when given)."""
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=ETL_DIR, check=False, text=True,
        stdout=subprocess.PIPE, env=env,
    )


def _relay(result: subprocess.CompletedProcess[str]) -> None:
    if result.stdout:
        sys.stdout.write(result.stdout)
        sys.stdout.flush()


def _events(result: subprocess.CompletedProcess[str]) -> list[dict]:
    """The ETL's JSON log lines (structlog writes JSON when stdout is a pipe)."""
    events = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


def _load_command(name: str, result: subprocess.CompletedProcess[str]) -> int:
    """Relay a load's output, record its run ids, and classify its exit."""
    _relay(result)
    events = _events(result)
    run_ids = sorted(
        {e["run_id"] for e in events if e.get("event") == "run_started" and "run_id" in e}
    )
    _github_output({"run_ids": ",".join(map(str, run_ids))})
    if result.returncode == 0:
        return 0
    if any(e.get("event") == "run_in_progress" for e in events):
        raise BusyError(f"{name}: another grocery load holds the run lock; nothing was loaded")
    raise JobError(f"{name} exited {result.returncode}; the run row says why")


def _http(method: str, url: str, headers: dict[str, str] | None = None) -> tuple[int, dict, str]:
    """One request: (status, headers, body). Connection errors give status 0."""
    data = b"" if method == "POST" else None
    request = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, dict(response.headers), body
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return 0, {}, type(exc).__name__


def _retry_after(headers: dict, default: float, cap: float = 30.0) -> float:
    """Seconds to wait from a Retry-After header.

    The header's value is kept between 0 and ``cap``. A missing,
    unparseable or non-finite value (nan, inf) gives ``default``.
    """
    value = {k.lower(): v for k, v in headers.items()}.get("retry-after", "")
    try:
        seconds = float(value)
    except ValueError:
        return default
    if not math.isfinite(seconds):
        return default
    return min(max(seconds, 0.0), cap)


def _delays() -> list[float]:
    """Waits between attempts; DAILY_JOB_RETRY_DELAYS overrides (comma list, seconds)."""
    raw = os.environ.get("DAILY_JOB_RETRY_DELAYS")
    if raw:
        return [float(x) for x in raw.split(",") if x.strip()]
    return [5, 10, 20, 40, 60, 60]


def _get_json(url: str, what: str) -> dict:
    """GET with retries on connection errors and on 503 (honouring Retry-After)."""
    delays = _delays()
    for attempt in range(len(delays) + 1):
        status, headers, body = _http("GET", url)
        if status == 200:
            try:
                return json.loads(body)
            except ValueError:
                raise JobError(f"{what} did not answer JSON") from None
        if attempt == len(delays) or status not in (0, 502, 503, 504):
            raise JobError(f"{what} answered {status or body}")
        wait = _retry_after(headers, delays[attempt]) if status == 503 else delays[attempt]
        print(f"{what}: {status or body}, trying again in {wait:g} s", flush=True)
        time.sleep(wait)
    raise JobError(f"{what} did not answer")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_migrate(_: argparse.Namespace) -> int:
    result = _etl("alembic", "upgrade", "head")
    _relay(result)
    if result.returncode != 0:
        raise JobError(f"alembic upgrade head exited {result.returncode}")
    print("migrate: database is at the ETL's head revision")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    latest = yesterday()
    if args.start or args.end:
        if not (args.start and args.end):
            raise JobError("give both start and end, or neither")
        if args.end < args.start:
            raise JobError(f"end {args.end} is before start {args.start}")
        if args.end > latest:
            raise JobError(f"end {args.end} is after yesterday ({latest}) in America/Chicago")
        plan = {
            "mode": "replace", "start": args.start.isoformat(), "end": args.end.isoformat(),
            "days": (args.end - args.start).days + 1, "through": args.end.isoformat(),
        }
    else:
        through = args.through or latest
        result = _etl("src.grocery_cli", "pending-dates", "--through", through.isoformat())
        if result.returncode != 0:
            _relay(result)
            raise JobError(f"pending-dates exited {result.returncode}")
        # pending-dates prints one JSON object as its last stdout line.
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        try:
            pending = json.loads(lines[-1])
        except (IndexError, ValueError):
            _relay(result)
            raise JobError("pending-dates printed no JSON line") from None
        plan = {"mode": "gap-fill", **pending, "through": through.isoformat()}
    print(json.dumps(plan))
    _github_output(plan)
    return 0


def _date_folder(root: Path, day: date) -> Path:
    return root / "daily" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"


def cmd_generate(args: argparse.Namespace) -> int:
    if (args.start is None) != (args.end is None):
        raise JobError("give both start and end, or neither")
    if args.start is not None and args.end < args.start:
        raise JobError(f"end {args.end} is before start {args.start}")
    chain = _chain(args)
    out: Path = args.output
    if out.exists() and any(out.iterdir()):
        raise JobError(f"{out} is not empty: the sim must start from a fresh folder")
    env = _sim_env()
    sim = [SIM_PYTHON, "-m", "knot_shore"]

    def run(*cli: str) -> None:
        print(f"sim: {' '.join(cli)}", flush=True)
        done = subprocess.run([*sim, *cli], env=env, check=False)
        if done.returncode != 0:
            raise JobError(f"sim {cli[0]} exited {done.returncode}")

    if args.start is None:
        # Nothing to load: the sim's init writes the chain's stores, from
        # which the ETL refreshes the store dimension on every run.
        run("init", "--chain", chain, "--output", str(out))
        print(f"generate: {chain} dimension files written to {out}")
        return 0

    # The sim's calendar, and so the range it can generate, ends at
    # knot_shore.config.CALENDAR_END.
    probe = subprocess.run(
        [SIM_PYTHON, "-c", "from knot_shore.config import CALENDAR_END; print(CALENDAR_END)"],
        env=env, check=False, text=True, stdout=subprocess.PIPE,
    )
    if probe.returncode == 0 and probe.stdout.strip():
        last = date.fromisoformat(probe.stdout.strip())
        if args.end > last:
            raise JobError(
                f"end {args.end} is after {last}, the last date the sim's calendar supports"
            )

    # The chain's file holds its seed, so none is passed here. backfill
    # writes exactly the range, in one process; the sim's tests show its
    # files equal those of run for the same dates.
    days = (args.end - args.start).days + 1
    run("init", "--chain", chain, "--output", str(out))
    run("backfill", "--chain", chain, "--start-date", args.start.isoformat(),
        "--days", str(days), "--output", str(out))
    missing = [
        d.isoformat()
        for d in (args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1))
        if not (_date_folder(out, d) / "store_summary.csv").is_file()
    ]
    if missing:
        raise JobError(f"the sim did not write {len(missing)} date(s), first {missing[0]}")
    print(f"generate: {chain} {args.start}..{args.end} written to {out}")
    return 0


def _chain_setting(args: argparse.Namespace) -> str:
    """``--chain``, else KS_CHAIN, as given."""
    value = (getattr(args, "chain", None) or os.environ.get(CHAIN_ENV, "")).strip()
    if not value:
        raise JobError(f"{CHAIN_ENV} is not set: name the chain to generate and load "
                       "(reference-8 or knot-shore, or the path of a chain folder)")
    return value


def chain_folder(value: str) -> Path | None:
    """The folder a chain setting names, resolved, or None when the
    setting is a name. A value with a path separator, or starting with a
    dot, is a path; it must name a folder holding chain.yaml. The folder
    reaches the sim as one argument, never through a shell, and as an
    absolute path, so it cannot be read as an option. A control
    character is refused: the job writes the chain to $GITHUB_OUTPUT as
    key=value lines, and a line break would start a key of its own."""
    if not ("/" in value or "\\" in value or value.startswith(".")):
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise JobError(f"{CHAIN_ENV} holds a control character; give the chain folder's "
                       "path on one line")
    folder = Path(value).resolve()
    if not (folder / "chain.yaml").is_file():
        raise JobError(f"{CHAIN_ENV}={value!r} is not a folder holding chain.yaml")
    return folder


def _check_chain_id(value: str, source: str) -> str:
    if not CHAIN_ID.fullmatch(value):
        raise JobError(f"{source}={value!r} is not a chain id: lower-case letters, digits "
                       "and hyphens, starting with a letter or digit, at most 64")
    return value


def _sim_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != SIM_DATABASE_ENV}


def _chain(args: argparse.Namespace) -> str:
    """What the sim's --chain gets: the chain's name, or its folder's
    absolute path."""
    value = _chain_setting(args)
    folder = chain_folder(value)
    return str(folder) if folder else _check_chain_id(value, CHAIN_ENV)


def _chain_id(args: argparse.Namespace) -> str:
    """The id of the chain the setting names. For a folder the sim's own
    loader reads and validates its chain.yaml."""
    value = _chain_setting(args)
    folder = chain_folder(value)
    if folder is None:
        return _check_chain_id(value, CHAIN_ENV)
    probe = subprocess.run(
        [SIM_PYTHON, "-c", "import sys; from knot_shore.chain import load_chain; "
         "print(load_chain(sys.argv[1]).chain_id)", str(folder)],
        env=_sim_env(), check=False, text=True, stdout=subprocess.PIPE,
    )
    if probe.returncode != 0:
        raise JobError(f"the sim could not read the chain in {folder} "
                       f"(exit {probe.returncode}; its message is above)")
    return _check_chain_id(probe.stdout.strip(), f"the chain id in {folder / 'chain.yaml'}")


def _chain_rules() -> list[str]:
    """``--rules-path`` for the ETL when KS_CHAIN is a chain folder with
    its own detection_rules.yaml; otherwise nothing, and the ETL picks
    the rules from the sim's manifest."""
    value = os.environ.get(CHAIN_ENV, "").strip()
    folder = chain_folder(value) if value else None
    if folder is None or not (folder / "detection_rules.yaml").is_file():
        return []
    return ["--rules-path", str(folder / "detection_rules.yaml")]


def chain_problem(wanted: str, recorded: str | None, *, has_rows: bool) -> str | None:
    """Why loading ``wanted`` into a database would be wrong, or None.
    ``recorded`` is the chain the runs recorded (``latest_recorded_chain``,
    the ETL's rule); ``has_rows`` whether the landing tables hold any
    store rows."""
    advice = (f"Point the job at a database for {wanted}, or set {CHAIN_ENV} to the chain "
              "the database holds (docs/runbook.md, Switching the live chain).")
    if recorded is not None and recorded != wanted:
        return (f"the database holds the {recorded} chain and {CHAIN_ENV} is {wanted}: "
                f"loading would mix two chains' store ids in one history. {advice}")
    if recorded is None and has_rows and wanted != UNRECORDED_CHAIN:
        return (f"the database holds grocery history loaded before runs recorded their "
                f"chain, which is the {UNRECORDED_CHAIN} chain, and {CHAIN_ENV} is "
                f"{wanted}. {advice}")
    return None


def _has_chain_column() -> bool:
    """Whether ops.pipeline_runs has the ETL's chain_id column yet."""
    return bool(_query(
        "SELECT 1 AS present FROM information_schema.columns WHERE table_schema = 'ops' "
        "AND table_name = 'pipeline_runs' AND column_name = 'chain_id'"
    ))


def latest_recorded_chain(
    runs: list[dict[str, object]],
) -> tuple[str | None, int | None]:
    """The chain the database holds by the ETL's rule (``loaded_chain_id``):
    that of the latest run naming one that succeeded or committed dates
    (run-daily keeps the dates it loaded before a failure; a refused run
    commits none). ``runs`` are the runs naming a chain, newest first.
    (None, None) when none counts."""
    for run_row in runs:
        if run_row["status"] == "succeeded" or run_row["business_date_from"] is not None:
            return str(run_row["chain_id"]), int(str(run_row["run_id"]))
    return None, None


def _recorded_chain() -> tuple[str | None, int | None]:
    """The chain the database's runs recorded; (None, None) when none did."""
    if not _has_chain_column():
        return None, None
    return latest_recorded_chain(_query(
        "SELECT chain_id, run_id, status, business_date_from FROM ops.pipeline_runs "
        "WHERE chain_id IS NOT NULL ORDER BY run_id DESC"
    ))


def cmd_chain_check(args: argparse.Namespace) -> int:
    """Stop before anything is generated unless the database holds the
    chain the job is set to load, or is empty."""
    wanted = _chain_id(args)
    recorded, run_id = _recorded_chain()
    has_rows = bool(_query(
        "SELECT EXISTS (SELECT 1 FROM grocery.store_daily_metrics) AS has_rows"
    )[0]["has_rows"])
    _github_output({"chain_id": wanted, "database_chain": recorded or ""})
    problem = chain_problem(wanted, recorded, has_rows=has_rows)
    if problem:
        raise JobError(problem)
    if recorded:
        print(f"chain-check: {CHAIN_ENV} is {wanted}; the database holds {recorded} "
              f"(recorded by run {run_id})")
    elif has_rows:
        print(f"chain-check: {CHAIN_ENV} is {wanted}; the database holds history loaded "
              f"before runs recorded their chain, which is {UNRECORDED_CHAIN}")
    else:
        print(f"chain-check: {CHAIN_ENV} is {wanted}; the database has no grocery rows yet, "
              f"so the first load records {wanted}")
    return 0


def _macro(args: argparse.Namespace) -> list[str]:
    return ["--with-macro"] if args.with_macro else []


# What started a run, recorded in the job summary and, through the ETL,
# in ops.pipeline_runs.trigger: GitHub's own schedule, or a dispatch of
# the workflow, either from Cloud Scheduler (which sends cloud-scheduler
# as the dispatch's trigger input) or by hand (manual, the default).
TRIGGER_ENV = "KS_RUN_TRIGGER"
SCHEDULE_TRIGGER = "github-schedule"
DISPATCH_TRIGGERS = ("manual", "cloud-scheduler")
# The ETL's rule for ops.pipeline_runs.trigger (its migration 0004 and its
# CLI's --trigger), so a name the job accepts is never refused by the load.
TRIGGER_NAME = re.compile(r"[a-z0-9_-]{1,32}")


def run_trigger(event: str, requested: str) -> str:
    """The trigger name for a workflow run, from ``github.event_name`` and
    the dispatch's ``trigger`` input."""
    requested = requested.strip()
    if event == "schedule":
        return SCHEDULE_TRIGGER
    if event == "workflow_dispatch":
        name = requested or "manual"
        if name in DISPATCH_TRIGGERS:
            return name
    raise JobError(f"cannot name the trigger of a {event or 'unknown'} event with input "
                   f"{requested!r}: a dispatch's trigger input is one of "
                   f"{', '.join(DISPATCH_TRIGGERS)}")


def _trigger_name(value: str) -> str:
    if not TRIGGER_NAME.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"expected a lower-case name such as cloud-scheduler, got {value!r}")
    return value


def _given_trigger(args: argparse.Namespace) -> str | None:
    """The run's trigger: ``--trigger`` (already checked by the parser),
    else KS_RUN_TRIGGER stripped, held to the same rule; empty means none."""
    if args.trigger:
        return str(args.trigger)
    value = os.environ.get(TRIGGER_ENV, "").strip()
    if not value:
        return None
    if not TRIGGER_NAME.fullmatch(value):
        raise JobError(f"{TRIGGER_ENV}={value!r} is not a trigger name: 1 to 32 lower-case "
                       "letters, digits, hyphens or underscores")
    return value


def cmd_trigger(args: argparse.Namespace) -> int:
    trigger = run_trigger(args.event, args.requested)
    print(f"trigger: {trigger}")
    _github_output({"trigger": trigger})
    return 0


def _etl_accepts(command: str, option: str) -> bool:
    """Whether the ETL's grocery CLI ``command`` lists ``option`` in its help."""
    result = _etl("src.grocery_cli", command, "--help")
    return result.returncode == 0 and option in (result.stdout or "")


def _load_with_trigger(command: str, args: argparse.Namespace, *cli: str) -> int:
    """Run an ETL load. With a trigger (``--trigger`` or KS_RUN_TRIGGER),
    the ETL gets it in KS_RUN_TRIGGER, and as ``--trigger`` too when the
    pinned ETL's command accepts that option."""
    trigger = _given_trigger(args)
    env = None
    extra: list[str] = []
    if trigger:
        env = {**os.environ, TRIGGER_ENV: trigger}
        if _etl_accepts(command, "--trigger"):
            extra = ["--trigger", trigger]
        print(f"{command}: trigger {trigger}", flush=True)
    result = _etl("src.grocery_cli", command, *cli, *_chain_rules(), *_macro(args), *extra,
                  env=env)
    return _load_command(command, result)


def cmd_load(args: argparse.Namespace) -> int:
    return _load_with_trigger(
        "run-daily", args, "--sim-output-root", str(args.output),
        "--through", args.through.isoformat(),
    )


def cmd_replace(args: argparse.Namespace) -> int:
    return _load_with_trigger(
        "backfill", args, "--sim-output-root", str(args.output),
        "--start", args.start.isoformat(), "--end", args.end.isoformat(),
    )


def _redetect_report(result: subprocess.CompletedProcess[str]) -> dict | None:
    """The one JSON line the ETL's redetect prints, among its log lines."""
    for event in _events(result):
        if "flags_by_rule" in event:
            return event
    return None


def redetect_summary(report: dict) -> str:
    """The job summary of a redetect: the flags per rule before and after,
    the dates that change and whether anything was kept (Markdown)."""
    kept = not report.get("dry_run", True)
    rows = report.get("flags_by_rule") or {}
    lines = [
        f"### Redetect {report['start']} to {report['end']}"
        + ("" if kept else " (dry run: nothing was kept)"),
        "",
        f"Chain: {report.get('chain_id') or 'not recorded'}. "
        f"Dates whose flags change: {report.get('dates_changed', 0)}. "
        f"Flags added: {report.get('flags_added', 0)}, "
        f"removed: {report.get('flags_removed', 0)}.",
        "",
        "| Rule | Before | After | Change |",
        "|---|---:|---:|---:|",
    ]
    before_total = after_total = 0
    for rule in sorted(rows):
        before, after = int(rows[rule]["before"]), int(rows[rule]["after"])
        before_total += before
        after_total += after
        lines.append(f"| `{rule}` | {before:,} | {after:,} | {after - before:+,} |")
    lines.append(f"| **All rules** | **{before_total:,}** | **{after_total:,}** | "
                 f"**{after_total - before_total:+,}** |")
    orphans = report.get("triage_rows_without_flag")
    lines.append("")
    if orphans is None:
        lines.append("The database has no triage schema.")
    else:
        lines.append(f"Triage rows in the range left without their flag: {orphans}.")
    if kept:
        lines.append("")
        lines.append("The change is kept. The daily workflow, dispatched next, rebuilds "
                     "the marts, refreshes the portal's pages and exports to BigQuery.")
    return "\n".join(lines) + "\n"


def cmd_redetect(args: argparse.Namespace) -> int:
    """Run the ETL's ``grocery_cli redetect`` over ``--start..--end``, with
    the rules of the chain the database holds (or the chain folder's own
    rules file), print its report and write it to the job summary. With
    ``--dry-run`` the ETL rolls everything back, run row included."""
    if args.end < args.start:
        raise JobError(f"end {args.end} is before start {args.start}")
    cli = ["--start", args.start.isoformat(), "--end", args.end.isoformat()]
    if args.dry_run:
        cli.append("--dry-run")
    trigger = _given_trigger(args)
    env = None
    if trigger:
        env = {**os.environ, TRIGGER_ENV: trigger}
        cli += ["--trigger", trigger]
    result = _etl("src.grocery_cli", "redetect", *cli, *_chain_rules(), env=env)
    _relay(result)
    if result.returncode != 0:
        if any(e.get("event") == "run_in_progress" for e in _events(result)):
            raise BusyError("redetect: another grocery load holds the run lock; nothing changed")
        raise JobError(f"redetect exited {result.returncode}; its log above says why"
                       + ("" if args.dry_run else ", and the run row records it"))
    report = _redetect_report(result)
    if report is None:
        raise JobError("redetect printed no report")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(redetect_summary(report))
    rows = report.get("flags_by_rule") or {}
    _github_output({
        "dry_run": "true" if report.get("dry_run", True) else "false",
        "dates_changed": report.get("dates_changed", 0),
        "flags_added": report.get("flags_added", 0),
        "flags_removed": report.get("flags_removed", 0),
        "flags_before": sum(int(r["before"]) for r in rows.values()),
        "flags_after": sum(int(r["after"]) for r in rows.values()),
        "triage_rows_without_flag": report.get("triage_rows_without_flag"),
    })
    return 0


# The incremental marts each pick the dates to rebuild from their own
# max(load_id), read at different moments, so a load that commits during a
# build can move a mart's watermark past a date it never selected. Every
# ETL load holds the session-level run lock (src.grocery_load.RUN_LOCK_KEY)
# for its whole run, so the build holds it too: a load started meanwhile
# stops as busy, and the build waits for a load that is still running, up
# to BUILD_LOCK_WAIT_SECONDS. If the lock's session is lost during the
# build, the server releases the lock, so the build compares the newest
# landing load id from before the build with the one after it and fails
# when a load committed in between.
BUILD_LOCK_WAIT_SECONDS = 600
BUILD_LOCK_POLL_SECONDS = 10
# The lock's session is idle for the whole build. libpq's TCP keepalives
# (probe after 30 s of quiet, every 10 s, give up after 3 misses) keep a
# quiet connection from being dropped by the network on the way and
# notice a dead one within a minute, instead of after the system default
# of two hours.
LOCK_KEEPALIVES: dict[str, object] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def _run_lock_key() -> int:
    """The ETL's run lock key, from the pinned ETL itself."""
    sys.path.insert(0, str(ETL_DIR))
    from src.grocery_load import RUN_LOCK_KEY  # noqa: PLC0415

    return int(RUN_LOCK_KEY)


class _RunLock:
    """A database session that can take and release the run lock. Database
    errors are reported by exception type only."""

    def __init__(self, key: int) -> None:
        self.key = key
        self.engine = _engine(LOCK_KEEPALIVES)
        self.conn: Any = None

    def _scalar(self, sql: str) -> Any:
        from sqlalchemy import text  # noqa: PLC0415
        from sqlalchemy.exc import SQLAlchemyError  # noqa: PLC0415

        try:
            if self.conn is None:
                self.conn = self.engine.connect()
            value = self.conn.execute(text(sql), {"key": self.key}).scalar_one()
            self.conn.commit()
            return value
        except SQLAlchemyError as exc:
            raise JobError(f"run lock query failed ({type(exc).__name__})") from None

    def try_lock(self) -> bool:
        return bool(self._scalar("SELECT pg_try_advisory_lock(:key)"))

    def unlock(self) -> None:
        self._scalar("SELECT pg_advisory_unlock(:key)")

    def close(self) -> None:
        """Ends the session, which also releases a lock it still holds."""
        if self.conn is not None:
            self.conn.close()
        self.engine.dispose()


def _run_lock_session(key: int) -> Any:
    return _RunLock(key)


NEWEST_LOAD_ID_SQL = (
    "SELECT greatest("
    "(SELECT max(load_id) FROM grocery.store_daily_metrics), "
    "(SELECT max(load_id) FROM grocery.department_daily_metrics), "
    "(SELECT max(load_id) FROM grocery.anomaly_flags), "
    "(SELECT max(load_id) FROM grocery.promotions)) AS load_id"
)


def _newest_load_id() -> int | None:
    """The newest load id in the grocery landing tables (None when they
    are empty), read on a connection of its own."""
    value = _query(NEWEST_LOAD_ID_SQL)[0]["load_id"]
    return None if value is None else int(value)


# dbt --vars for the build, as YAML or JSON. Only the compose stack's
# short knot-shore mode sets it: its window holds a few weeks, and the
# warehouse's published totals (expected_net_sales_by_chain) cover whole
# years of a chain, so that mode replaces them. Production never sets it.
DBT_VARS_ENV = "KS_DBT_VARS"


def _dbt_build(dbt_python: str) -> int:
    """``run_dbt.py build`` in the ETL's warehouse folder, with
    ``--vars $KS_DBT_VARS`` when that is set; dbt's output goes straight
    to this process's output."""
    command = [dbt_python, "run_dbt.py", "build"]
    extra = os.environ.get(DBT_VARS_ENV, "").strip()
    if extra:
        command += ["--vars", extra]
    try:
        return subprocess.run(command, cwd=ETL_DIR / "warehouse", check=False).returncode
    except OSError as exc:
        raise JobError(f"could not start {dbt_python} ({type(exc).__name__})") from None


def cmd_build_marts(args: argparse.Namespace) -> int:
    """Build the dbt marts incrementally while holding the run lock, then
    record the build's results (``_record_dbt_results``) whatever dbt's
    exit code was. Recording never changes this command's outcome."""
    ran: dict[str, Any] = {}
    try:
        return _build_marts_under_lock(args, ran)
    finally:
        if ran:
            _record_dbt_results(ran["load_id"], ran["started_at"])


def _build_marts_under_lock(args: argparse.Namespace, ran: dict[str, Any]) -> int:
    """The build under the run lock. Fills ``ran`` with the newest load id
    and the time just before dbt started, once dbt has run."""
    lock = _run_lock_session(_run_lock_key())
    waited = 0.0
    locked = False
    try:
        while not lock.try_lock():
            if waited >= BUILD_LOCK_WAIT_SECONDS:
                raise JobError(f"a grocery load held the grocery run lock for "
                               f"{waited:g} s; the marts were not built")
            print(f"build-marts: a grocery load holds the run lock, trying again in "
                  f"{BUILD_LOCK_POLL_SECONDS} s", flush=True)
            time.sleep(BUILD_LOCK_POLL_SECONDS)
            waited += BUILD_LOCK_POLL_SECONDS
        locked = True
        print("build-marts: holding the grocery run lock; no load can start until the "
              "build ends", flush=True)
        before = _newest_load_id()
        started_at = datetime.now(UTC)
        code = _dbt_build(args.dbt_python)
        ran.update(load_id=before, started_at=started_at)
        locked = False
        released = _release(lock)
        if code != 0:
            raise JobError(f"dbt build exited {code}")
        if not released:
            after = _newest_load_id()
            if after != before:
                raise JobError(
                    f"the grocery run lock's session was lost and load {after} committed "
                    f"during the build (the newest load before it was {before}); a mart "
                    "may have read part of it, so the marts must be built again"
                )
        return 0
    finally:
        try:
            if locked:
                _release(lock)
        finally:
            lock.close()


# How long the ETL's recorder may take before the job gives up on it.
DBT_RECORD_TIMEOUT_SECONDS = 60


def _record_dbt_results(load_id: int | None, started_at: datetime) -> bool:
    """Record the build that just ran: the ETL's ``python -m src.dbt_results
    record`` reads the run_results.json and manifest.json dbt left in the
    warehouse's target folder and writes ops.dbt_builds and
    ops.dbt_test_results. ``--not-before`` is when dbt started, so a file
    from an earlier build is refused. A recorder that is missing (an ETL
    pinned before it), fails, or runs past DBT_RECORD_TIMEOUT_SECONDS
    only prints a warning: recording never fails the pipeline. Returns
    whether the build was recorded."""
    target = ETL_DIR / "warehouse" / "target"
    command = [
        sys.executable, "-m", "src.dbt_results", "record",
        "--results", str(target / "run_results.json"),
        "--manifest", str(target / "manifest.json"),
        "--not-before", started_at.isoformat(),
    ]
    if load_id is not None:
        command += ["--load-id", str(load_id)]
    try:
        result = subprocess.run(
            command, cwd=ETL_DIR, check=False, timeout=DBT_RECORD_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        reason = f"the recorder ran past {DBT_RECORD_TIMEOUT_SECONDS} s"
    except OSError as exc:
        reason = f"could not start the recorder ({type(exc).__name__})"
    else:
        if result.returncode == 0:
            print("build-marts: recorded the build's results in ops.dbt_builds", flush=True)
            return True
        reason = f"the recorder exited {result.returncode}; its log line above says why"
    print(f"::warning title=dbt results not recorded::{reason}. The build's outcome is "
          "unchanged; only the pipeline page's record of it is missing.", flush=True)
    return False


def _release(lock: Any) -> bool:
    """Release the run lock; False when that failed. A failure means the
    session was lost: the server releases a session's locks when the
    session ends, as close() then makes sure, but a load may have taken
    the lock during the build, which cmd_build_marts then checks."""
    try:
        lock.unlock()
    except JobError as exc:
        print(f"build-marts: warning: could not release the grocery run lock ({exc}); "
              "it is released when the session closes", file=sys.stderr, flush=True)
        return False
    print("build-marts: released the grocery run lock", flush=True)
    return True


COUNTS_SQL = (
    "SELECT (SELECT count(*) FROM grocery.store_daily_metrics) AS store, "
    "(SELECT count(*) FROM grocery.department_daily_metrics) AS department, "
    "(SELECT count(*) FROM grocery.anomaly_flags) AS flags"
)


def _has_trigger_column() -> bool:
    """Whether ops.pipeline_runs has the ETL's trigger column yet."""
    return bool(_query(
        "SELECT 1 AS present FROM information_schema.columns WHERE table_schema = 'ops' "
        "AND table_name = 'pipeline_runs' AND column_name = 'trigger'"
    ))


def cmd_status(args: argparse.Namespace) -> int:
    """Data through, a run row and row counts. With ``--run-ids`` (the load
    step's ``run_ids``), the run row is the newest of those, so a load
    started elsewhere after this job's load is not reported as this job's
    run; without them, the newest run row."""
    ids = [int(x) for x in args.run_ids.split(",") if x.strip()]
    through = _query("SELECT max(date) AS d FROM grocery.store_daily_metrics")[0]["d"]
    trigger_column = ', "trigger"' if _has_trigger_column() else ""
    columns = ("SELECT run_id, status, macro_status, business_date_from, business_date_to, "
               f"rows_store, rows_department, rows_flags, started_at, finished_at{trigger_column} "
               "FROM ops.pipeline_runs ")
    if ids:
        runs = _query(columns + "WHERE run_id = ANY(:ids) ORDER BY run_id DESC LIMIT 1",
                      {"ids": ids})
    else:
        runs = _query(columns + "ORDER BY run_id DESC LIMIT 1")
    counts = dict(_query(COUNTS_SQL)[0])
    chain = _recorded_chain()[0]
    last = None
    if runs:
        last = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in runs[0].items()}
    status = {
        "data_through": through.isoformat() if through else None,
        "chain_id": chain,
        "last_run": last,
        "counts": counts,
    }
    print(json.dumps(status))
    _github_output({
        "data_through": status["data_through"],
        "run_id": last["run_id"] if last else None,
        "run_status": last["status"] if last else None,
        "macro_status": last["macro_status"] if last else None,
        "rows_store": last["rows_store"] if last else None,
        "rows_department": last["rows_department"] if last else None,
        "rows_flags": last["rows_flags"] if last else None,
        "run_trigger": last.get("trigger") if last else None,
        "chain_id": chain,
    })
    return 0


def cmd_counts(_: argparse.Namespace) -> int:
    row = _query(COUNTS_SQL)[0]
    print(f"store={row['store']} department={row['department']} flags={row['flags']}")
    return 0


def cmd_clean_day_flags(args: argparse.Namespace) -> int:
    """Flags per rule on the store-days the sim did not inject an anomaly
    into, over a range, read from the sim's anomaly logs in ``--output``.
    A rule that flags clean store-days every day has drifted from the
    data its thresholds were fitted on."""
    days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
    injected: set[tuple[str, int]] = set()
    for day in days:
        log_file = _date_folder(args.output, day) / "anomaly_log.csv"
        if not log_file.is_file():
            raise JobError(f"no anomaly log for {day} in {args.output}")
        with log_file.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                injected.add((row["date_key"], int(row["store_id"])))
    store_days = _query(
        "SELECT DISTINCT date, store_id FROM grocery.store_daily_metrics "
        "WHERE date BETWEEN :s AND :e",
        {"s": args.start, "e": args.end},
    )
    clean = {(r["date"].isoformat(), r["store_id"]) for r in store_days} - injected
    flags = _query(
        "SELECT date, store_id, rule_id FROM grocery.anomaly_flags WHERE date BETWEEN :s AND :e",
        {"s": args.start, "e": args.end},
    )
    by_rule: dict[str, int] = {}
    for f in flags:
        if (f["date"].isoformat(), f["store_id"]) in clean:
            by_rule[f["rule_id"]] = by_rule.get(f["rule_id"], 0) + 1
    print(json.dumps({
        "clean_store_days": len(clean),
        "flags_on_clean_days": dict(sorted(by_rule.items())),
    }))
    return 0


def cmd_warm(args: argparse.Namespace) -> int:
    _get_json(args.api_url.rstrip("/") + "/health", "the API's /health")
    print("warm: the API answered /health")
    return 0


# Statuses worth waiting out: no answer (0), and the gateway errors a
# cold API causes. The portal's revalidate route answers 502 when it
# cannot read the API's /freshness in time, and a front end can answer
# 504 while the API is starting.
TRANSIENT_STATUSES = frozenset({0, 502, 504})


def _reason(body: str) -> str:
    """The ``reason`` (or ``detail``) of a JSON answer, else its first 80
    characters."""
    try:
        payload = json.loads(body) if body.startswith("{") else {}
    except ValueError:
        payload = {}
    return str(payload.get("reason") or payload.get("detail") or body[:80])


def revalidate_decision(status: int, reason: str) -> tuple[bool, str]:
    """For an answer other than 200 from the portal's revalidate route:
    whether to try again after the next wait, and the error to report if
    not, or once the waits are used up."""
    if status in TRANSIENT_STATUSES:
        if status == 502:
            return True, "the portal kept its cache: it could not read the API's /freshness (502)"
        if status == 504:
            return True, "the portal's revalidate route timed out (504)"
        return True, f"the portal did not answer ({reason})"
    if status == 409 and reason == "run_in_progress":
        return True, "a pipeline run is still in progress (409 run_in_progress)"
    if status == 503:
        return False, f"the portal's revalidation is disabled (503: {reason})"
    if status == 401:
        return False, ("the portal refused the token (401): REVALIDATE_SECRET differs "
                       "between the job and the portal")
    if status == 409 and reason == "upstream_serving_fixtures":
        return False, ("the portal kept its cache: the API is serving its bundled fixtures, "
                       "not the database (409)")
    return False, f"revalidation answered {status} ({reason})"


# A page rendered while the API is slow is built from the portal's
# fixtures, and the portal keeps that render for FALLBACK_RETRY_SECONDS
# (lib/api-mode.ts) instead of until the next clear. Reading it again
# within that time returns the cached render. The first request after it
# returns the old render once more and renders the page again in the
# background (Next's stale-while-revalidate), and a request after that
# gets the new render. So such a page is recovered on its own: the job
# waits the lifetime out, plus a margin, then reads only the pages that
# fell back, RECOVERY_READS times RECOVERY_READ_WAIT_SECONDS apart, and
# does that for at most RECOVERY_ROUNDS rounds (a render can fall back
# again). A clear would drop every page, and at a few hundred pages
# rendering them all again costs more than the step's time and the API's
# connection pool allow.
FALLBACK_RETRY_SECONDS = 300
RECOVERY_MARGIN_SECONDS = 15
RECOVERY_ROUNDS = 2
RECOVERY_READS = 4
RECOVERY_READ_WAIT_SECONDS = 10

# A page that says it was built from the database through another date
# is kept until the next clear, so waiting cannot recover it: the job
# clears the portal again (a re-clear) and warms every page again. The
# waits before each re-clear double from RECLEAR_FIRST_WAIT_SECONDS and
# together never exceed this budget, so a real outage still fails the
# step within a few minutes.
RECLEAR_WAIT_BUDGET_SECONDS = 210
RECLEAR_FIRST_WAIT_SECONDS = 30


def reclear_waits(budget: float = RECLEAR_WAIT_BUDGET_SECONDS) -> list[float]:
    """The waits before each re-clear: doubling, the last one cut to what
    is left of ``budget``."""
    waits: list[float] = []
    wait: float = RECLEAR_FIRST_WAIT_SECONDS
    while sum(waits) < budget:
        waits.append(min(wait, budget - sum(waits)))
        wait *= 2
    return waits


class RevalidationLog:
    """What the revalidate step had to do, for the job summary: how often
    it cleared the portal again, how many recovery rounds it ran, how
    many requests it repeated after a wait, and which pages came back
    built from something other than the database through the expected
    date."""

    def __init__(self) -> None:
        self.reclears = 0
        self.recovery_rounds = 0
        self.retries = 0
        self.fallback_pages: list[str] = []
        self.pages: int | None = None
        self._lock = threading.Lock()

    def retried(self) -> None:
        """Count one repeated request; pages are warmed from several threads."""
        with self._lock:
            self.retries += 1

    def write(self) -> None:
        _github_output({
            "revalidate_reclears": self.reclears,
            "revalidate_recovery_rounds": self.recovery_rounds,
            "revalidate_retries": self.retries,
            "revalidate_fallback_pages": " ".join(self.fallback_pages),
            "revalidate_pages": "" if self.pages is None else self.pages,
        })


def _clear_portal(portal_url: str, secret: str, expected: date | None,
                  log: RevalidationLog) -> str:
    """POST /api/revalidate until it answers 200 or revalidate_decision
    says to stop; returns the data_through the portal read from the API."""
    url = portal_url.rstrip("/") + "/api/revalidate"
    delays = _delays()
    for attempt in range(len(delays) + 1):
        status, _, body = _http("POST", url, {"Authorization": f"Bearer {secret}"})
        if status == 200:
            try:
                payload = json.loads(body)
            except ValueError:
                raise JobError("the portal's answer is not JSON") from None
            through = payload.get("data_through")
            print(f"revalidate: the portal cleared its cached pages (data through {through})")
            _github_output({"portal_data_through": through})
            if expected is not None and through != expected.isoformat():
                raise JobError(f"the portal read data through {through} from the API, "
                               f"expected {expected}")
            if not through:
                raise JobError("the portal's answer has no data_through")
            return str(through)
        retry, message = revalidate_decision(status, _reason(body))
        if not retry or attempt == len(delays):
            raise JobError(message)
        print(f"revalidate: {message}, trying again in {delays[attempt]:g} s", flush=True)
        log.retried()
        time.sleep(delays[attempt])
    raise JobError("revalidation did not succeed")


def cmd_revalidate(args: argparse.Namespace) -> int:
    """POST /api/revalidate with the secret as a bearer token, read the
    warm list from the API, then render and check every page on it. The
    route only clears the portal's cache; it renders nothing.
    revalidate_decision says which answers are waited out with the
    backoff (no answer, 502, 504, 409 run_in_progress) and which fail at
    once (401 and 503: the token or the portal's setting is wrong; 409
    upstream_serving_fixtures: the API is not on its database). A page
    rendered from the portal's fixtures is recovered on its own
    (recover_pages); a page from the database with another date leads to
    a re-clear and a second pass over every page
    (RECLEAR_WAIT_BUDGET_SECONDS). The list is read once, after the first
    clear: the portal has just woken the API, and the data does not
    change during the run."""
    secret = os.environ.get("REVALIDATE_SECRET")
    if not secret:
        raise JobError("REVALIDATE_SECRET is not set")
    log = RevalidationLog()
    try:
        through = _clear_portal(args.portal_url, secret, args.through, log)
        pages = warm_list(args.api_url)
        log.pages = len(pages)
        stores = sum(p.startswith("/stores/") for p in pages)
        departments = sum(p.startswith("/departments/") for p in pages)
        print(f"revalidate: warming {len(pages)} pages ({len(INDEX_PAGES)} index pages, "
              f"{stores} stores, {departments} departments) from the API's lists, the first "
              f"alone, then {PAGE_CONCURRENCY} at a time", flush=True)
        waits = reclear_waits()
        while True:
            wrong = _warm(args.portal_url, through, log, pages)
            for path, _ in wrong:
                if path not in log.fallback_pages:
                    log.fallback_pages.append(path)
            other_date = [_shown(p, a) for p, a in wrong if a.get("data-source") == "database"]
            fell_back = [p for p, a in wrong if a.get("data-source") != "database"]
            if other_date:
                if log.reclears == len(waits):
                    raise JobError(
                        f"portal pages not built from the database through {through} after "
                        f"{log.reclears} re-clear(s): " + "; ".join(other_date))
                wait = waits[log.reclears]
                log.reclears += 1
                print(f"revalidate: {len(other_date)} page(s) show the database through "
                      f"another date and stay cached until a clear: {'; '.join(other_date)}. "
                      f"Re-clear {log.reclears} of at most {len(waits)} in {wait:g} s, then "
                      "every page is warmed again", flush=True)
                time.sleep(wait)
                through = _clear_portal(args.portal_url, secret, args.through, log)
                continue
            if fell_back:
                still = recover_pages(args.portal_url, through, log, fell_back)
                if still:
                    raise JobError(
                        f"portal pages not built from the database through {through} after "
                        f"{log.recovery_rounds} recovery round(s): " + "; ".join(still))
            break
        if log.reclears or log.recovery_rounds:
            print(f"revalidate: every page is from the database through {through} after "
                  f"{log.reclears} re-clear(s) and {log.recovery_rounds} recovery round(s)")
        return 0
    finally:
        log.write()


def recover_pages(portal_url: str, through: str, log: RevalidationLog,
                  pages: Sequence[str]) -> list[str]:
    """Bring back pages the portal rendered from its fixtures, without a
    clear: wait out the fallback's lifetime, then read each page until it
    shows the database through ``through`` (the first read starts the new
    render). Up to RECOVERY_ROUNDS rounds; returns the pages still wrong,
    each as "path (what it showed)"."""
    remaining = list(pages)
    problems: list[str] = []
    for _ in range(RECOVERY_ROUNDS):
        wait = FALLBACK_RETRY_SECONDS + RECOVERY_MARGIN_SECONDS
        log.recovery_rounds += 1
        print(f"revalidate: {len(remaining)} page(s) built from the portal's fixtures: "
              f"{' '.join(remaining)}. Recovery round {log.recovery_rounds} of at most "
              f"{RECOVERY_ROUNDS}: the portal renders them again after {FALLBACK_RETRY_SECONDS}"
              f" s, so reading them again in {wait:g} s", flush=True)
        time.sleep(wait)

        def visit(path: str) -> str | None:
            found = "no answer"
            for read in range(RECOVERY_READS):
                if read:
                    time.sleep(RECOVERY_READ_WAIT_SECONDS)
                status, attrs = _page_freshness(portal_url, path)
                if (status == 200 and attrs.get("data-source") == "database"
                        and attrs.get("data-through") == through):
                    print(f"page {path}: database through {through} (recovered)", flush=True)
                    return None
                found = _describe(status, attrs)
            return f"{path} ({found})"

        results = _each_page(remaining, visit)
        problems = [problem for problem in results if problem]
        remaining = [path for path, problem in zip(remaining, results) if problem]
        if not remaining:
            return []
    return problems


# A run that loads nothing changes neither the marts nor any page when
# the earlier runs left both up to date. A scheduled run (the Cloud
# Scheduler dispatch or the GitHub backup cron) then skips the dbt build
# and the warm-up; the check of the pages still runs. It reads all of it
# from the API's /health (grocery_pipeline): on_target, so the data
# reaches its freshness target; the run before this one in recent_runs
# succeeded, so no dbt build or warm-up was left failed; and every mart
# is current, that is, built from the newest load (marts.mart_builds,
# as the API checks it). Anything else, a manual run included, means the
# whole run: a backup after a run that loaded the day and then failed in
# dbt or the warm-up must repair it.
QUIET_TRIGGERS = ("github-schedule", "cloud-scheduler")


def quiet_run(days: int | None, trigger: str, health: dict,
              run_id: int | None) -> tuple[bool, str]:
    """Whether a run may skip the dbt build and the warm-up, and why.
    ``run_id`` is this run's own row, which /health lists first."""
    if days is None:
        return False, "the plan gave no date count"
    if days:
        return False, f"{days} date(s) loaded"
    if trigger not in QUIET_TRIGGERS:
        return False, f"started by {trigger or 'an unnamed trigger'}"
    pipeline = health.get("grocery_pipeline") or {}
    if pipeline.get("on_target") is not True:
        return False, (f"the API is not on its freshness target (on_target "
                       f"{pipeline.get('on_target')!r})")
    if run_id is None:
        return False, "this run's id is unknown, so the run before it cannot be found"
    earlier = [r for r in pipeline.get("recent_runs") or []
               if isinstance(r, dict) and r.get("run_id") != run_id]
    if not earlier:
        return False, "the API lists no run before this one"
    previous = earlier[0]
    if previous.get("status") != "succeeded":
        return False, (f"the run before this one, run {previous.get('run_id')}, is "
                       f"{previous.get('status')!r}")
    marts = pipeline.get("marts")
    if not isinstance(marts, dict) or not marts:
        return False, "the API reports no marts"
    behind = sorted(name for name, mart in marts.items()
                    if not (isinstance(mart, dict) and mart.get("current") is True))
    if behind:
        return False, f"marts not built from the newest load: {', '.join(behind)}"
    return True, (f"nothing to load, run {previous.get('run_id')} succeeded, every mart "
                  f"is current and the API serves the database through "
                  f"{pipeline.get('data_through')}, its target")


def _optional_int(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {value!r}") from None


def cmd_quiet_check(args: argparse.Namespace) -> int:
    health: dict = {}
    if args.days == 0 and args.trigger in QUIET_TRIGGERS:
        try:
            health = _get_json(args.api_url.rstrip("/") + "/health", "the API's /health")
        except JobError as exc:
            print(f"quiet-check: {exc}; running the build and the warm-up", flush=True)
    skip, reason = quiet_run(args.days, args.trigger, health, args.run_id)
    print(f"quiet-check: {'skipping' if skip else 'running'} the dbt build and the "
          f"warm-up: {reason}")
    _github_output({"skip_build": "true" if skip else "false", "skip_reason": reason})
    return 0


# The element that states what a page was built from: the data-freshness
# line on most pages, the evaluation-window note on
# /about/detection-quality. Either carries data-source and data-through.
FRESHNESS_ATTRS = re.compile(r'<[^>]*\sdata-source="[^"]*"[^>]*>')

# The pages a run warms and checks: these five index and insight pages,
# then a drilldown for every store the API lists in /summary/stores and
# every department in /summary/departments. The list is read from the API
# at run time, never from the portal's build: a store that opened after
# the portal's last build is listed by the API from its opening day, and
# the portal renders its page on the first request. A store that has not
# opened yet is in no list, so its page is neither warmed nor checked.
INDEX_PAGES = ("/", "/stores", "/departments", "/exceptions", "/about/detection-quality")
# Pages rendered at once after the first. Each store page makes about one
# uncached API request (the store dimension is shared under the data tag),
# so four renders keep the API, which runs one instance with a request
# concurrency of 8 and a database pool of 2 plus 1 overflow, within its
# limits; beyond four the renders were CPU-bound in a local measurement.
PAGE_CONCURRENCY = 4


def _ids(payload: dict, key: str, field: str, what: str) -> list[int]:
    rows = payload.get(key)
    if not isinstance(rows, list) or not rows:
        raise JobError(f"{what} lists no {key}")
    ids: set[int] = set()
    for row in rows:
        value = row.get(field) if isinstance(row, dict) else None
        if not isinstance(value, int) or isinstance(value, bool):
            raise JobError(f"{what} has a row without an integer {field}")
        ids.add(value)
    return sorted(ids)


def warm_list(api_url: str) -> tuple[str, ...]:
    """The pages to warm and check, from the API's store and department
    lists, store and department ids in ascending order."""
    base = api_url.rstrip("/")
    stores = _ids(_get_json(base + "/summary/stores", "the API's /summary/stores"),
                  "stores", "store_id", "the API's /summary/stores")
    departments = _ids(
        _get_json(base + "/summary/departments", "the API's /summary/departments"),
        "departments", "department_id", "the API's /summary/departments")
    return (*INDEX_PAGES, *(f"/stores/{n}" for n in stores),
            *(f"/departments/{n}" for n in departments))


_Result = TypeVar("_Result")


def _each_page(pages: Sequence[str], visit: Callable[[str], _Result]) -> list[_Result]:
    """``visit`` every page: the first alone, since after a clear it wakes
    the API and the database once, then the rest PAGE_CONCURRENCY at a
    time. Results come back in the list's order."""
    if not pages:
        return []
    first = visit(pages[0])
    with ThreadPoolExecutor(max_workers=PAGE_CONCURRENCY) as pool:
        return [first, *pool.map(visit, pages[1:])]


PAGE_ATTEMPTS = 3


def _page_freshness(portal_url: str, path: str) -> tuple[int, dict[str, str]]:
    status, _, html = _http("GET", portal_url.rstrip("/") + path)
    tag = FRESHNESS_ATTRS.search(html) if status == 200 else None
    attrs = dict(re.findall(r'(data-[a-z-]+)="([^"]*)"', tag.group(0))) if tag else {}
    return status, attrs


def _describe(status: int, attrs: dict[str, str]) -> str:
    if status != 200:
        return f"status {status or 'no answer'}"
    if attrs:
        return (f"data-source={attrs.get('data-source')!r} "
                f"data-through={attrs.get('data-through')!r}")
    return "no element with data-source"


def _warm(portal_url: str, through: str, log: RevalidationLog,
          pages: Sequence[str]) -> list[tuple[str, dict[str, str]]]:
    """Render every page in ``pages`` once, right after a clear, and
    return the pages that answered 200 but were not built from the
    database through ``through``, with what their freshness element
    said: the portal now caches that render, so reading the page again
    at once cannot help. No answer, 502 or 504 is waited out with the
    job's backoff, and any other status gets PAGE_ATTEMPTS tries; a page
    that still answers an error, or has no element saying what it was
    built from, fails the step. Each page's time, retries included, is
    logged."""
    delays = _delays()

    def visit(path: str) -> tuple[str, int, dict[str, str]]:
        started = time.monotonic()
        tries = 0
        for attempt in range(len(delays) + 1):
            status, attrs = _page_freshness(portal_url, path)
            if status == 200:
                break
            if status not in TRANSIENT_STATUSES:
                tries += 1
            if attempt == len(delays) or tries == PAGE_ATTEMPTS:
                break
            print(f"page {path}: {_describe(status, attrs)}, trying again in "
                  f"{delays[attempt]:g} s", flush=True)
            log.retried()
            time.sleep(delays[attempt])
        elapsed = round((time.monotonic() - started) * 1000)
        found = _describe(status, attrs)
        if status == 200 and attrs.get("data-source") == "database" \
                and attrs.get("data-through") == through:
            print(f"page {path}: database through {through} ({elapsed} ms)", flush=True)
        elif status == 200 and attrs:
            print(f"page {path}: {found}, cached by the portal until the next clear "
                  f"({elapsed} ms)", flush=True)
        else:
            print(f"page {path}: {found} ({elapsed} ms)", flush=True)
        return path, status, attrs

    wrong: list[tuple[str, dict[str, str]]] = []
    broken: list[str] = []
    for path, status, attrs in _each_page(pages, visit):
        if status != 200 or not attrs:
            broken.append(f"{path} ({_describe(status, attrs)})")
        elif not (attrs.get("data-source") == "database" and attrs.get("data-through") == through):
            wrong.append((path, attrs))
    if broken:
        raise JobError(f"portal pages not built from the database through {through}: "
                       + "; ".join(broken + [_shown(p, a) for p, a in wrong]))
    return wrong


def _shown(path: str, attrs: dict[str, str]) -> str:
    return f"{path} ({_describe(200, attrs)})"


def warm_pages(portal_url: str, through: str, log: RevalidationLog,
               pages: Sequence[str]) -> list[str]:
    """Render every page in ``pages`` once (``_warm``) and return those
    that answered 200 but were not built from the database through
    ``through``, each as "path (what it showed)"."""
    return [_shown(p, a) for p, a in _warm(portal_url, through, log, pages)]


def check_pages(portal_url: str, through: str, pages: Sequence[str]) -> None:
    """GET every page in ``pages``; each must answer 200 and say it was
    built from the database through ``through``. No answer, 502 or 504 is
    waited out with the job's backoff; any other problem gets
    PAGE_ATTEMPTS tries in all, then the step fails. The first page is
    read alone, the rest PAGE_CONCURRENCY at a time."""
    delays = _delays()

    def visit(path: str) -> str | None:
        started = time.monotonic()
        tries = 0
        for attempt in range(len(delays) + 1):
            status, attrs = _page_freshness(portal_url, path)
            ok = (status == 200 and attrs.get("data-source") == "database"
                  and attrs.get("data-through") == through)
            if ok:
                elapsed = round((time.monotonic() - started) * 1000)
                print(f"page {path}: database through {through} ({elapsed} ms)", flush=True)
                return None
            if status not in TRANSIENT_STATUSES:
                tries += 1
            found = _describe(status, attrs)
            if attempt == len(delays) or tries == PAGE_ATTEMPTS:
                return f"{path} ({found})"
            print(f"page {path}: {found}, trying again in {delays[attempt]:g} s", flush=True)
            time.sleep(delays[attempt])
        return f"{path} (no answer)"

    problems = [problem for problem in _each_page(pages, visit) if problem]
    if problems:
        raise JobError(f"portal pages not built from the database through {through}: "
                       + "; ".join(problems))


def cmd_verify(args: argparse.Namespace) -> int:
    through = args.through.isoformat()
    fresh = _get_json(args.api_url.rstrip("/") + "/freshness", "the API's /freshness")
    last_run = fresh.get("last_run") or {}
    if fresh.get("source") != "database":
        raise JobError(f"the API serves source {fresh.get('source')!r} "
                       f"({fresh.get('reason')}), not the database")
    if fresh.get("data_through") != through:
        raise JobError(
            f"the API reports data through {fresh.get('data_through')}, expected {through}"
        )
    if args.run_id is not None and last_run.get("run_id") != args.run_id:
        raise JobError(f"the API's last run is {last_run.get('run_id')}, expected {args.run_id}")
    if last_run.get("status") != "succeeded":
        raise JobError(f"the API's last run is {last_run.get('status')!r}, expected 'succeeded'")
    print(f"verify: the API serves the database through {through} (run {last_run.get('run_id')})")
    pages = warm_list(args.api_url)
    check_pages(args.portal_url, through, pages)
    print(f"verify: all {len(pages)} pages the API lists show the database through {through}")
    return 0


# The macro refresh (FRED, BLS and USDA ERS) runs after the grocery load
# and may fail without failing it: the grocery data and the pages do not
# depend on it. This many failures in a row, counting only runs that
# tried the refresh, end the job failed so that someone looks.
MACRO_FAILURES_TO_FAIL = 3
# The count is kept twice: over every run, and over the runs the same
# scheduled trigger started. Each of these triggers runs at its own time
# of day, so a refresh that fails every morning shows in the morning
# trigger's count even when the afternoon backup run succeeds in
# between and resets the count over every run. A run by hand has no
# fixed time and is counted only among every run.
MACRO_TRIGGERS = QUIET_TRIGGERS


def _macro_streak(rows: list[dict[str, object]]) -> int:
    """How many of ``rows``, most recent first, failed before the first
    that did not."""
    streak = 0
    for row in rows:
        if row["macro_status"] != "failed":
            break
        streak += 1
    return streak


def macro_failure(rows: list[dict[str, object]], trigger: str | None = None) -> str | None:
    """Given run rows (``run_id``, ``macro_status``), most recent first,
    the error to fail the job with when the last MACRO_FAILURES_TO_FAIL
    runs that tried the macro refresh all failed; None otherwise. Rows
    whose refresh was skipped or not recorded are ignored. With
    ``trigger``, the rows are that trigger's runs and the error says so."""
    tried = [r for r in rows if r.get("macro_status") not in (None, "skipped")]
    recent = tried[:MACRO_FAILURES_TO_FAIL]
    if len(recent) < MACRO_FAILURES_TO_FAIL or any(
        r["macro_status"] != "failed" for r in recent
    ):
        return None
    ids = ", ".join(str(r["run_id"]) for r in recent)
    which = f"{trigger} runs" if trigger else "runs"
    other = (" Runs started another way may have refreshed the series since, so check "
             "what differs at this trigger's time of day.") if trigger else ""
    return (
        f"the macro refresh failed in each of the last {MACRO_FAILURES_TO_FAIL} {which} that "
        f"tried it (runs {ids}). The grocery data is loaded and the portal's pages are "
        "refreshed; the macro series are going stale. The load step's log shows which "
        f"source failed (docs/runbook.md, When a run fails).{other}"
    )


def _macro_runs(trigger: str | None = None) -> list[dict[str, object]]:
    """The last MACRO_FAILURES_TO_FAIL runs that tried the macro refresh,
    most recent first: every run, or the runs ``trigger`` started."""
    params: dict[str, object] = {"n": MACRO_FAILURES_TO_FAIL}
    only = ""
    if trigger:
        only = "AND trigger = :trigger "
        params["trigger"] = trigger
    rows = _query(
        "SELECT run_id, macro_status FROM ops.pipeline_runs "
        f"WHERE macro_status IS NOT NULL AND macro_status <> 'skipped' {only}"
        "ORDER BY run_id DESC LIMIT :n",
        params,
    )
    return [dict(r) for r in rows]


def cmd_macro_check(args: argparse.Namespace) -> int:
    """Fail when the macro refresh has failed MACRO_FAILURES_TO_FAIL times
    in a row, over every run or over the runs this run's scheduled
    trigger started; report a shorter run of failures and carry on."""
    trigger = _given_trigger(args)
    if trigger not in MACRO_TRIGGERS:
        trigger = None
    rows = _macro_runs()
    own = _macro_runs(trigger) if trigger else []
    streak = _macro_streak(rows)
    outputs: dict[str, object] = {"macro_failures_in_a_row": streak}
    if trigger:
        outputs["macro_failures_in_a_row_for_trigger"] = _macro_streak(own)
    _github_output(outputs)
    message = macro_failure(rows) or (macro_failure(own, trigger) if trigger else None)
    if message:
        raise JobError(message)
    if not rows:
        print("macro-check: no run has tried the macro refresh yet")
    elif streak:
        print(f"macro-check: {streak} failure{'s' if streak > 1 else ''} in a row; "
              f"the job fails at {MACRO_FAILURES_TO_FAIL}")
    else:
        print(f"macro-check: the last macro refresh succeeded (run {rows[0]['run_id']})")
    own_streak = _macro_streak(own)
    if own_streak:
        print(f"macro-check: {own_streak} failure{'s' if own_streak > 1 else ''} in a row "
              f"for {trigger} runs; the job fails at {MACRO_FAILURES_TO_FAIL}")
    return 0


def cmd_mark_failed(args: argparse.Namespace) -> int:
    """Leave the runs this job wrote as failed, or record one failed run
    if the job failed before it started any."""
    ids = [int(x) for x in args.run_ids.split(",") if x.strip()]
    if ids:
        rows = _query(
            "UPDATE ops.pipeline_runs SET status = 'failed', "
            "finished_at = coalesce(finished_at, now()), "
            "detail = left(concat_ws('; ', detail, CAST(:reason AS text)), 500) "
            "WHERE run_id = ANY(:ids) AND status <> 'failed' RETURNING run_id",
            {"ids": ids, "reason": args.reason}, write=True,
        )
        changed = [r["run_id"] for r in rows]
        print(f"mark-failed: run(s) {', '.join(map(str, ids))} are failed"
              f"{' (changed ' + ', '.join(map(str, changed)) + ')' if changed else ''}")
    else:
        # The failure must be recorded even with a bad trigger name.
        try:
            trigger = _given_trigger(args)
        except JobError as exc:
            print(f"mark-failed: {exc}; recording the failure without a trigger",
                  file=sys.stderr)
            trigger = None
        if trigger and _has_trigger_column():
            sql = ('INSERT INTO ops.pipeline_runs (started_at, finished_at, status, detail, '
                   '"trigger") VALUES (now(), now(), \'failed\', left(:reason, 500), '
                   ':trigger) RETURNING run_id')
        else:
            sql = ("INSERT INTO ops.pipeline_runs (started_at, finished_at, status, detail) "
                   "VALUES (now(), now(), 'failed', left(:reason, 500)) RETURNING run_id")
        rows = _query(sql, {"reason": args.reason, "trigger": trigger}, write=True)
        ids = [r["run_id"] for r in rows]
        print(f"mark-failed: no run was started; run {ids[0]} records the failure")
    _github_output({"failed_run_ids": ",".join(map(str, ids))})
    return 0


# Demo workspaces of signed-in triage (the ETL's revision 0008, decision
# 0019) expire after 24 hours. The database deletes them; their users are
# then deleted at Clerk with its Backend API, so a demo leaves no account
# behind. Only a user the purge left with no workspace at all is deleted,
# and only when Clerk shows an account the demo sign-up made: a generated
# username and no GitHub link, email address or phone number. Anyone else
# who started a demo (someone signed in with GitHub) keeps their account.
CLERK_API_URL = "https://api.clerk.com/v1"
CLERK_KEY_ENV = "CLERK_SECRET_KEY"
CLERK_TIMEOUT_SECONDS = 15
# Waits before the second and third try of one user's deletion, after no
# answer, 429 or a 5xx; a Retry-After header is honoured up to 10 s.
CLERK_RETRY_DELAYS = (2.0, 5.0)
# The database holds user ids to this shape (triage.members_user_id_check);
# anything else is never put into a URL.
CLERK_USER_ID = re.compile(r"[A-Za-z0-9_]{1,64}")
# The portal's demo sign-up (lib/auth/demo-credentials.ts) makes these.
DEMO_USERNAME = re.compile(r"demo_[0-9a-f]{16}")
PURGE_SQL = "SELECT user_id FROM triage.purge_expired_demos() AS purged (user_id)"
PURGE_PRESENT_SQL = (
    "SELECT to_regprocedure('triage.purge_expired_demos()') IS NOT NULL AS present"
)


def _clerk_call(method: str, user_id: str, secret: str) -> tuple[int, bytes]:
    """One Backend API call on one user, tried again after no answer, 429
    or a 5xx: the last HTTP status (0: no answer) and the body of a 2xx.
    Neither the key nor the user id is printed, here or by the caller."""
    url = f"{CLERK_API_URL}/users/{user_id}"
    headers = {"Authorization": f"Bearer {secret}", "User-Agent": "knot-shore-daily-job"}
    status = 0
    for attempt in range(len(CLERK_RETRY_DELAYS) + 1):
        request = urllib.request.Request(url, method=method, headers=headers)
        retry_headers: dict = {}
        try:
            with urllib.request.urlopen(request, timeout=CLERK_TIMEOUT_SECONDS) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, retry_headers = exc.code, dict(exc.headers or {})
        except (urllib.error.URLError, OSError):
            status = 0
        if status not in (0, 429) and status < 500:
            return status, b""
        if attempt < len(CLERK_RETRY_DELAYS):
            time.sleep(_retry_after(retry_headers, CLERK_RETRY_DELAYS[attempt], cap=10.0))
    return status, b""


def _clerk_delete(user_id: str, secret: str) -> int:
    """DELETE one user at Clerk: the last HTTP status (0: no answer)."""
    return _clerk_call("DELETE", user_id, secret)[0]


def is_generated_demo_account(user: object) -> bool:
    """True only for an account the portal's demo sign-up made: a
    generated username and no external account, email address or phone
    number. Anything missing or of another shape is not one."""
    if not isinstance(user, dict):
        return False
    username = user.get("username")
    if not isinstance(username, str) or not DEMO_USERNAME.fullmatch(username):
        return False
    return all(user.get(field) == [] for field in
               ("external_accounts", "email_addresses", "phone_numbers"))


def _clerk_demo_account(user_id: str, secret: str) -> tuple[int, bool]:
    """GET one user: the status, and whether it is a generated demo account."""
    status, body = _clerk_call("GET", user_id, secret)
    if not 200 <= status < 300:
        return status, False
    try:
        user = json.loads(body)
    except ValueError:
        return status, False
    return status, is_generated_demo_account(user)


def clerk_outcome(statuses: Sequence[int]) -> tuple[int, int, str]:
    """(deleted, failed, a summary of the failures by status) for the last
    status of each user's deletion. 404 counts as deleted: the user is
    already gone at Clerk."""
    deleted = sum(1 for s in statuses if 200 <= s < 300 or s == 404)
    failures: dict[str, int] = {}
    for s in statuses:
        if not (200 <= s < 300 or s == 404):
            name = "no answer" if s == 0 else f"HTTP {s}"
            failures[name] = failures.get(name, 0) + 1
    summary = ", ".join(f"{n} x {name}" for name, n in sorted(failures.items()))
    return deleted, len(statuses) - deleted, summary


def cmd_purge_demos(_: argparse.Namespace) -> int:
    """Run triage.purge_expired_demos() as the owner, then delete each user
    it returns at Clerk. Skipped with a note when the database has no
    triage schema yet. Without CLERK_SECRET_KEY the database rows are
    still purged and Clerk is skipped. A Clerk error is a warning, never a
    failure: the purge has committed by then, and the run goes on."""
    present = _query(PURGE_PRESENT_SQL)
    if not present or not present[0]["present"]:
        print("purge-demos: the database has no triage schema yet (the ETL's revision "
              "0008); nothing to purge")
        _github_output({"purge_status": "no-schema", "purged_users": 0})
        return 0
    user_ids = [str(r["user_id"]) for r in _query(PURGE_SQL, write=True)]
    count = len(user_ids)
    print(f"purge-demos: expired demo workspaces deleted; {count} user"
          f"{'' if count == 1 else 's'} left with no workspace")
    values: dict[str, object] = {"purge_status": "purged", "purged_users": count,
                                 "clerk_deleted": 0, "clerk_failed": 0}
    if not count:
        _github_output(values)
        return 0
    secret = os.environ.get(CLERK_KEY_ENV, "").strip()
    if not secret:
        print(f"purge-demos: warning: {CLERK_KEY_ENV} is not set, so the {count} user"
              f"{'' if count == 1 else 's'} were not deleted at Clerk", file=sys.stderr)
        values["purge_status"] = "clerk-skipped"
        _github_output(values)
        return 0
    statuses: list[int] = []
    refused = kept = 0
    for user_id in user_ids:
        if not CLERK_USER_ID.fullmatch(user_id):
            refused += 1
            continue
        status, generated = _clerk_demo_account(user_id, secret)
        if status == 404 or not 200 <= status < 300:
            # Already gone (404 counts as deleted), or Clerk did not answer.
            statuses.append(status)
        elif not generated:
            kept += 1
        else:
            statuses.append(_clerk_delete(user_id, secret))
    deleted, failed, summary = clerk_outcome(statuses)
    failed += refused
    if refused:
        summary = ", ".join(x for x in (summary, f"{refused} x not a user id") if x)
    print(f"purge-demos: deleted {deleted} of {count} at Clerk")
    if kept:
        print(f"purge-demos: kept {kept} account{'' if kept == 1 else 's'} the demo sign-up "
              f"did not make (signed in another way)")
    if failed:
        print(f"purge-demos: warning: {failed} of {count} could not be deleted at Clerk "
              f"({summary}); delete them by hand (docs/runbook.md, Signed-in triage)",
              file=sys.stderr)
    values.update({"clerk_deleted": deleted, "clerk_failed": failed, "clerk_kept": kept,
                   "purge_status": "clerk-failed" if failed else "purged"})
    _github_output(values)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="daily_job.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    chain = sub.add_parser("chain-check")
    plan = sub.add_parser("plan")
    plan.add_argument("--through", type=_iso)
    plan.add_argument("--start", type=_iso)
    plan.add_argument("--end", type=_iso)
    gen = sub.add_parser("generate")
    load = sub.add_parser("load")
    rep = sub.add_parser("replace")
    rep.add_argument("--start", type=_iso, required=True)
    rep.add_argument("--end", type=_iso, required=True)
    gen.add_argument("--start", type=_iso)
    gen.add_argument("--end", type=_iso)
    for p in (gen, load, rep):
        p.add_argument("--output", type=Path, required=True)
    for p in (gen, chain):
        p.add_argument("--chain", help=f"chain id (default: ${CHAIN_ENV})")
    load.add_argument("--through", type=_iso, required=True)
    for p in (load, rep):
        p.add_argument("--with-macro", action="store_true")
        p.add_argument("--trigger", type=_trigger_name)
    marts = sub.add_parser("build-marts")
    marts.add_argument("--dbt-python", required=True)
    status = sub.add_parser("status")
    status.add_argument("--run-ids", default="",
                        help="this job's run ids (the load step's run_ids), comma separated")
    sub.add_parser("counts")
    clean = sub.add_parser("clean-day-flags")
    clean.add_argument("--output", type=Path, required=True)
    clean.add_argument("--start", type=_iso, required=True)
    clean.add_argument("--end", type=_iso, required=True)
    warm = sub.add_parser("warm")
    warm.add_argument("--api-url", required=True)
    reval = sub.add_parser("revalidate")
    reval.add_argument("--portal-url", required=True)
    reval.add_argument("--api-url", required=True)
    reval.add_argument("--through", type=_iso)
    verify = sub.add_parser("verify")
    verify.add_argument("--api-url", required=True)
    verify.add_argument("--portal-url", required=True)
    verify.add_argument("--through", type=_iso, required=True)
    verify.add_argument("--run-id", type=int)
    macro = sub.add_parser("macro-check")
    macro.add_argument("--trigger", type=_trigger_name)
    mark = sub.add_parser("mark-failed")
    mark.add_argument("--run-ids", default="")
    mark.add_argument("--reason", required=True)
    mark.add_argument("--trigger", type=_trigger_name)
    quiet = sub.add_parser("quiet-check")
    quiet.add_argument("--api-url", required=True)
    quiet.add_argument("--days", type=_optional_int, required=True)
    quiet.add_argument("--trigger", default="")
    quiet.add_argument("--run-id", type=_optional_int, default=None,
                       help="this run's own run id (the status step's run_id)")
    sub.add_parser("purge-demos")
    again = sub.add_parser("redetect")
    again.add_argument("--start", type=_iso, required=True)
    again.add_argument("--end", type=_iso, required=True)
    again.add_argument("--dry-run", action="store_true",
                       help="report what would change and keep nothing")
    again.add_argument("--trigger", type=_trigger_name)
    trig = sub.add_parser("trigger")
    trig.add_argument("--event", required=True)
    trig.add_argument("--requested", default="")
    return parser


COMMANDS = {
    "migrate": cmd_migrate, "plan": cmd_plan, "generate": cmd_generate, "load": cmd_load,
    "replace": cmd_replace, "status": cmd_status, "counts": cmd_counts,
    "clean-day-flags": cmd_clean_day_flags, "warm": cmd_warm, "revalidate": cmd_revalidate,
    "verify": cmd_verify, "macro-check": cmd_macro_check, "mark-failed": cmd_mark_failed,
    "trigger": cmd_trigger, "build-marts": cmd_build_marts, "chain-check": cmd_chain_check,
    "quiet-check": cmd_quiet_check, "purge-demos": cmd_purge_demos,
    "redetect": cmd_redetect,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except BusyError as exc:
        print(f"daily_job {args.command}: {exc}", file=sys.stderr)
        return EXIT_BUSY
    except JobError as exc:
        print(f"daily_job {args.command}: {exc}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
