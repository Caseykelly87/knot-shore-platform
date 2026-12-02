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

Commands::

    migrate                                      alembic upgrade head
    plan [--through D | --start D --end D]       which dates to load (JSON)
    generate --start D --end D --output DIR      run the sim into a fresh folder
    load --output DIR --through D [--with-macro]           run-daily (gap-fill)
    replace --output DIR --start D --end D [--with-macro]  backfill (re-load a range)
    status                                       data through, last run, row counts (JSON)
    counts                                       row counts as one line
    mark-failed --since TS --reason TEXT         close this job's runs as failed

``plan``, ``status`` and ``mark-failed`` also write their results as
``key=value`` lines to ``$GITHUB_OUTPUT`` when it is set. No command
prints the database URL or any part of it; database errors are reported
by exception type only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("America/Chicago")
SEED = 42
REPO_ROOT = Path(__file__).resolve().parent.parent
ETL_DIR = Path(os.environ.get("ETL_DIR") or REPO_ROOT / "services" / "etl").resolve()
SIM_PYTHON = os.environ.get("SIM_PYTHON") or "python3"
# The sim's realism layer uses a database only when this is set. The
# daily load must use the bundled economic fixture, so it is removed from
# the sim's environment.
SIM_DATABASE_ENV = "KNOT_SHORE_DB_URL"


class JobError(Exception):
    """A step failed; the message is safe to print."""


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


def _engine():  # type: ignore[no-untyped-def]
    sys.path.insert(0, str(ETL_DIR))
    from sqlalchemy import create_engine  # noqa: PLC0415
    from src.db import database_url_from_env  # noqa: PLC0415

    try:
        return create_engine(database_url_from_env())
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


def _etl(*args: str) -> subprocess.CompletedProcess[str]:
    """Run ``python -m <args>`` in the ETL checkout with this interpreter."""
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=ETL_DIR, check=False, text=True,
        stdout=subprocess.PIPE,
    )


def _relay(result: subprocess.CompletedProcess[str]) -> None:
    if result.stdout:
        sys.stdout.write(result.stdout)
        sys.stdout.flush()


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
    if args.end < args.start:
        raise JobError(f"end {args.end} is before start {args.start}")
    out: Path = args.output
    if out.exists() and any(out.iterdir()):
        raise JobError(f"{out} is not empty: the sim must start from a fresh folder")
    env = {k: v for k, v in os.environ.items() if k != SIM_DATABASE_ENV}
    sim = [SIM_PYTHON, "-m", "knot_shore"]

    def run(*cli: str) -> None:
        print(f"sim: {' '.join(cli)}", flush=True)
        done = subprocess.run([*sim, *cli], env=env, check=False)
        if done.returncode != 0:
            raise JobError(f"sim {cli[0]} exited {done.returncode}")

    run("init", "--seed", str(SEED), "--output", str(out))
    # run --date D writes D, the six days before it and the date a year
    # earlier, so one anchor every seven days covers the range.
    anchor = args.end
    while True:
        run("run", "--seed", str(SEED), "--date", anchor.isoformat(), "--output", str(out))
        if anchor - timedelta(days=6) <= args.start:
            break
        anchor -= timedelta(days=7)
    missing = [
        d.isoformat()
        for d in (args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1))
        if not (_date_folder(out, d) / "store_summary.csv").is_file()
    ]
    if missing:
        raise JobError(f"the sim did not write {len(missing)} date(s), first {missing[0]}")
    print(f"generate: {args.start}..{args.end} written to {out}")
    return 0


def _macro(args: argparse.Namespace) -> list[str]:
    return ["--with-macro"] if args.with_macro else []


def cmd_load(args: argparse.Namespace) -> int:
    result = _etl(
        "src.grocery_cli", "run-daily", "--sim-output-root", str(args.output),
        "--through", args.through.isoformat(), *_macro(args),
    )
    _relay(result)
    if result.returncode != 0:
        raise JobError(f"run-daily exited {result.returncode}; the run row says why")
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    result = _etl(
        "src.grocery_cli", "backfill", "--sim-output-root", str(args.output),
        "--start", args.start.isoformat(), "--end", args.end.isoformat(), *_macro(args),
    )
    _relay(result)
    if result.returncode != 0:
        raise JobError(f"backfill exited {result.returncode}; the run row says why")
    return 0


COUNTS_SQL = (
    "SELECT (SELECT count(*) FROM grocery.store_daily_metrics) AS store, "
    "(SELECT count(*) FROM grocery.department_daily_metrics) AS department, "
    "(SELECT count(*) FROM grocery.anomaly_flags) AS flags"
)


def cmd_status(_: argparse.Namespace) -> int:
    through = _query("SELECT max(date) AS d FROM grocery.store_daily_metrics")[0]["d"]
    runs = _query(
        "SELECT run_id, status, macro_status, business_date_from, business_date_to, "
        "rows_store, rows_department, rows_flags, started_at, finished_at "
        "FROM ops.pipeline_runs ORDER BY run_id DESC LIMIT 1"
    )
    counts = dict(_query(COUNTS_SQL)[0])
    last = None
    if runs:
        last = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in runs[0].items()}
    status = {
        "data_through": through.isoformat() if through else None,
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
    })
    return 0


def cmd_counts(_: argparse.Namespace) -> int:
    row = _query(COUNTS_SQL)[0]
    print(f"store={row['store']} department={row['department']} flags={row['flags']}")
    return 0


def cmd_mark_failed(args: argparse.Namespace) -> int:
    """Leave every run this job started as failed, or record one if the
    job failed before it started any."""
    since = args.since
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    rows = _query(
        "UPDATE ops.pipeline_runs SET status = 'failed', "
        "finished_at = coalesce(finished_at, now()), "
        "detail = concat_ws('; ', detail, CAST(:reason AS text)) "
        "WHERE started_at >= :since AND status <> 'failed' RETURNING run_id",
        {"since": since, "reason": args.reason}, write=True,
    )
    ids = [r["run_id"] for r in rows]
    if not ids:
        started = _query(
            "SELECT run_id FROM ops.pipeline_runs WHERE started_at >= :since",
            {"since": since},
        )
        if started:
            print("mark-failed: this job's runs are already marked failed")
            _github_output({"failed_run_ids": ",".join(str(r["run_id"]) for r in started)})
            return 0
        rows = _query(
            "INSERT INTO ops.pipeline_runs (started_at, finished_at, status, detail) "
            "VALUES (:since, now(), 'failed', :reason) RETURNING run_id",
            {"since": since, "reason": args.reason}, write=True,
        )
        ids = [r["run_id"] for r in rows]
    print(f"mark-failed: run(s) {', '.join(map(str, ids))} recorded as failed")
    _github_output({"failed_run_ids": ",".join(map(str, ids))})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="daily_job.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    plan = sub.add_parser("plan")
    plan.add_argument("--through", type=_iso)
    plan.add_argument("--start", type=_iso)
    plan.add_argument("--end", type=_iso)
    gen = sub.add_parser("generate")
    load = sub.add_parser("load")
    rep = sub.add_parser("replace")
    for p in (gen, rep):
        p.add_argument("--start", type=_iso, required=True)
        p.add_argument("--end", type=_iso, required=True)
    for p in (gen, load, rep):
        p.add_argument("--output", type=Path, required=True)
    load.add_argument("--through", type=_iso, required=True)
    for p in (load, rep):
        p.add_argument("--with-macro", action="store_true")
    sub.add_parser("status")
    sub.add_parser("counts")
    mark = sub.add_parser("mark-failed")
    mark.add_argument("--since", type=datetime.fromisoformat, required=True)
    mark.add_argument("--reason", required=True)
    return parser


COMMANDS = {
    "migrate": cmd_migrate, "plan": cmd_plan, "generate": cmd_generate, "load": cmd_load,
    "replace": cmd_replace, "status": cmd_status, "counts": cmd_counts,
    "mark-failed": cmd_mark_failed,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except JobError as exc:
        print(f"daily_job {args.command}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
