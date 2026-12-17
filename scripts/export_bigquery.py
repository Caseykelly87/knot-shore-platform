#!/usr/bin/env python3
"""Copy the landing tables and marts from Postgres to BigQuery, once a night.

Runs in the daily workflow's export job, after the load job has succeeded
(decision 0018, docs/bigquery.md). Postgres stays the serving database;
BigQuery gets a copy for analysis, and the same-store sales models in
bigquery/ are built from that copy.

Subcommands:

``export``
    Reads every table in scripts/bq_tables.py in one read-only
    REPEATABLE READ snapshot, writes each to a Parquet file with the
    schema bq_tables.py gives, and loads the file with a BigQuery batch
    load job (free; no Cloud Storage bucket, no streaming).

    Small tables are replaced whole every night. The six daily tables
    are partitioned by month, and a night replaces only the current
    month, the previous month and any month that holds a row with a
    load_id newer than the last one exported for that table. On Sundays,
    with --full, on a table's first export, when more than
    MAX_MONTHS months changed, or when load ids went back (the database
    was rebuilt), the whole table is replaced instead. A second run on
    the same Sunday (the backup cron) does not copy a table whole again.

    Each table loads on its own: a failure is recorded and the rest go
    on. After each load the row count in BigQuery is compared with the
    count read from Postgres. One row per table per night is appended to
    ks_meta.export_runs, which also holds each table's last exported
    load_id. The job summary gets a table of the results, and the exit
    status is 1 if any table failed.

    The export runs no BigQuery query: it reads history with tabledata
    (list_rows) and counts with table metadata, both free. A test checks
    that this file never calls a query.

``streak``
    Counts how many nights in a row the export has failed, this one
    included, from the workflow's run history on GitHub. Standard
    library only. The workflow opens an issue at 3.

Environment for ``export``: DATABASE_URL (the read-only export role's
connection string), BQ_PROJECT, and BQ_LOCATION (default US). The
connection string is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from bq_tables import TABLES, Table

# More changed months than this in one night means something rewrote
# history (a replace run over a long range): replace the whole table.
MAX_MONTHS = 6
# Sunday, in UTC: the weekly full copy that catches anything the load_id
# rule cannot see, such as a row deleted with nothing written after it.
FULL_COPY_WEEKDAY = 6
HISTORY_TABLE = "ks_meta.export_runs"
EXPORT_JOB_NAME = "Export to BigQuery"
ISSUE_AT = 3

HISTORY_SCHEMA = (
    ("night_id", "STRING", "REQUIRED"),
    ("table_name", "STRING", "REQUIRED"),
    ("finished_at", "TIMESTAMP", "REQUIRED"),
    ("mode", "STRING", "REQUIRED"),
    ("months", "STRING", "NULLABLE"),
    ("rows_read", "INT64", "NULLABLE"),
    ("rows_in_bigquery", "INT64", "NULLABLE"),
    ("max_load_id", "INT64", "NULLABLE"),
    ("status", "STRING", "REQUIRED"),
    ("error", "STRING", "NULLABLE"),
)


class ExportError(Exception):
    """A table could not be exported; the message says why."""


# ---------------------------------------------------------------- planning


def month_start(day: date) -> date:
    return day.replace(day=1)


def previous_month(month: date) -> date:
    return month.replace(year=month.year - 1, month=12) if month.month == 1 else \
        month.replace(month=month.month - 1)


def partition_id(month: date) -> str:
    return f"{month.year:04d}{month.month:02d}"


@dataclass(frozen=True)
class Plan:
    full: bool
    months: tuple[date, ...] = ()
    reason: str = ""


def plan_table(
    table: Table,
    *,
    today: date,
    full_night: bool,
    exists_in_bigquery: bool,
    watermark: int | None,
    max_load_id: int | None,
    changed_months: Iterable[date],
) -> Plan:
    """What to write for one table tonight."""
    if table.partition_column is None:
        return Plan(full=True, reason="small table, replaced every night")
    if full_night:
        return Plan(full=True, reason="weekly full copy")
    if not exists_in_bigquery:
        return Plan(full=True, reason="not in BigQuery yet")
    if watermark is None:
        return Plan(full=True, reason="no load_id exported before")
    if max_load_id is not None and max_load_id < watermark:
        return Plan(full=True, reason=f"load ids went back ({max_load_id} < {watermark})")
    current = month_start(today)
    months = {current, previous_month(current)} | {month_start(m) for m in changed_months}
    if len(months) > MAX_MONTHS:
        return Plan(full=True, reason=f"{len(months)} months changed")
    return Plan(full=False, months=tuple(sorted(months)), reason="changed months")


def last_watermarks(history: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Each table's highest load_id from a successful export."""
    marks: dict[str, int] = {}
    for row in history:
        if row.get("status") != "ok" or row.get("max_load_id") is None:
            continue
        name = str(row["table_name"])
        marks[name] = max(marks.get(name, int(row["max_load_id"])), int(row["max_load_id"]))
    return marks


def copied_whole_on(history: Iterable[Mapping[str, Any]], day: date) -> set[str]:
    """Tables already copied whole, successfully, on ``day`` (UTC). The
    daily workflow can run twice a day (the dispatched run and its backup
    cron); the second Sunday run then copies only the changed months."""
    done = set()
    for row in history:
        finished = row.get("finished_at")
        if isinstance(finished, str):
            finished = datetime.fromisoformat(finished)
        if (row.get("status") == "ok" and row.get("mode") == "full"
                and isinstance(finished, datetime) and finished.astimezone(UTC).date() == day):
            done.add(str(row["table_name"]))
    return done


def column_differences(table: Table, actual: Sequence[tuple[str, str, bool]] | None) -> list[str]:
    """Differences between bq_tables.py and the database's columns.

    ``actual`` is (name, type, nullable) in column order, with numeric
    written as numeric(p, s) like bq_tables.py does.
    """
    if not actual:
        return [f"{table.source} is not in the database, or the export role "
                "cannot read it"]
    expected = [(c.name, c.pg_type, c.nullable) for c in table.columns]
    if list(actual) == expected:
        return []
    problems = []
    want = {name: (kind, null) for name, kind, null in expected}
    have = {name: (kind, null) for name, kind, null in actual}
    for name in want.keys() - have.keys():
        problems.append(f"{table.source}.{name} is missing from the database")
    for name in have.keys() - want.keys():
        problems.append(f"{table.source}.{name} is new in the database (add it to bq_tables.py)")
    for name in want.keys() & have.keys():
        if want[name] != have[name]:
            problems.append(f"{table.source}.{name} is {have[name]} in the database, "
                            f"{want[name]} in bq_tables.py")
    if not problems:
        problems.append(f"{table.source}: the columns are in another order")
    return sorted(problems)


# ------------------------------------------------------------------ Postgres


COLUMNS_SQL = """
select table_schema || '.' || table_name, column_name,
       case when data_type = 'numeric'
            then 'numeric(' || numeric_precision || ', ' || numeric_scale || ')'
            else data_type end,
       is_nullable = 'YES'
from information_schema.columns
where table_schema in ('grocery', 'raw', 'marts', 'public_analytics')
order by table_schema, table_name, ordinal_position
"""


def read_columns(cur: Any) -> dict[str, list[tuple[str, str, bool]]]:
    cur.execute(COLUMNS_SQL)
    found: dict[str, list[tuple[str, str, bool]]] = {}
    for source, name, kind, nullable in cur.fetchall():
        found.setdefault(source, []).append((name, kind, bool(nullable)))
    return found


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def select_sql(table: Table, month: date | None) -> str:
    columns = ", ".join(quoted(c) for c in table.column_names)
    sql = f"select {columns} from {quoted(table.schema)}.{quoted(table.name)}"
    if month is not None:
        assert table.partition_column is not None
        col = quoted(table.partition_column)
        sql += (f" where {col} >= %(start)s and {col} < %(start)s::date + interval '1 month'")
    return sql


def month_params(month: date | None) -> dict[str, date]:
    return {} if month is None else {"start": month}


def max_load_id(cur: Any, table: Table) -> int | None:
    if "load_id" not in table.column_names:
        return None
    cur.execute(f"select max(load_id) from {quoted(table.schema)}.{quoted(table.name)}")
    value = cur.fetchone()[0]
    return None if value is None else int(value)


def changed_months(cur: Any, table: Table, watermark: int | None) -> list[date]:
    if table.partition_column is None or watermark is None:
        return []
    col = quoted(table.partition_column)
    cur.execute(f"select distinct date_trunc('month', {col})::date "
                f"from {quoted(table.schema)}.{quoted(table.name)} where load_id > %(mark)s",
                {"mark": watermark})
    return [row[0] for row in cur.fetchall()]


def read_rows(cur: Any, table: Table, month: date | None) -> list[tuple[Any, ...]]:
    cur.execute(select_sql(table, month), month_params(month))
    return list(cur.fetchall())


# ------------------------------------------------------------------- Parquet


def arrow_schema(table: Table) -> Any:
    import pyarrow as pa

    kinds = {
        "INT64": pa.int64(), "FLOAT64": pa.float64(), "STRING": pa.string(),
        "DATE": pa.date32(), "BOOL": pa.bool_(), "NUMERIC": pa.decimal128(38, 9),
    }
    return pa.schema([pa.field(c.name, kinds[c.bq_type], nullable=c.nullable)
                      for c in table.columns])


def write_parquet(table: Table, rows: Sequence[tuple[Any, ...]], path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = arrow_schema(table)
    arrays = []
    for index, column in enumerate(schema):
        values = [row[index] for row in rows]
        arrays.append(pa.array(values, type=column.type))
    pq.write_table(pa.Table.from_arrays(arrays, schema=schema), path)


# ------------------------------------------------------------------ BigQuery


def bq_schema(table: Table) -> list[Any]:
    from google.cloud import bigquery

    return [bigquery.SchemaField(c.name, c.bq_type, mode="NULLABLE" if c.nullable else "REQUIRED")
            for c in table.columns]


def load_config(table: Table) -> Any:
    """A Parquet load that replaces the table, or the month its
    destination names. The schema types every column: NUMERIC columns
    arrive as Parquet decimal(38, 9), which is NUMERIC's own precision
    and scale, so no value is rounded. decimal_target_types is left
    unset: it only applies when BigQuery detects the schema, and the
    service refuses a load job that sets it with a schema."""
    from google.cloud import bigquery

    config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.PARQUET,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        schema=bq_schema(table),
    )
    if table.partition_column is not None:
        config.time_partitioning = bigquery.TimePartitioning(
            type_=bigquery.TimePartitioningType.MONTH, field=table.partition_column)
        config.clustering_fields = list(table.clustering)
    return config


class BigQuery:
    """The few BigQuery calls the export makes. None of them is a query."""

    def __init__(self, project: str, location: str, night_id: str) -> None:
        from google.cloud import bigquery

        self.project = project
        self.night_id = night_id
        self.client = bigquery.Client(project=project, location=location)

    def ref(self, destination: str) -> str:
        return f"{self.project}.{destination}"

    def exists(self, destination: str) -> bool:
        from google.api_core.exceptions import NotFound

        try:
            self.client.get_table(self.ref(destination))
        except NotFound:
            return False
        return True

    def num_rows(self, destination: str) -> int:
        return int(self.client.get_table(self.ref(destination)).num_rows or 0)

    def load(self, table: Table, path: Path, partition: str | None) -> int:
        destination = self.ref(table.destination) + (f"${partition}" if partition else "")
        with path.open("rb") as handle:
            job = self.client.load_table_from_file(
                handle, destination, job_config=load_config(table),
                job_id_prefix=f"ks_export_{self.night_id}_")
        job.result()
        return int(job.output_rows or 0)

    def delete_partition(self, table: Table, partition: str) -> None:
        self.client.delete_table(f"{self.ref(table.destination)}${partition}",
                                 not_found_ok=True)

    def history(self) -> list[dict[str, Any]]:
        from google.api_core.exceptions import NotFound

        try:
            rows = self.client.list_rows(self.ref(HISTORY_TABLE))
            return [dict(row.items()) for row in rows]
        except NotFound:
            return []

    def append_history(self, records: Sequence[Mapping[str, Any]], path: Path) -> None:
        from google.cloud import bigquery

        with path.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, default=str) + "\n")
        config = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            schema=[bigquery.SchemaField(n, t, mode=m) for n, t, m in HISTORY_SCHEMA],
        )
        with path.open("rb") as handle:
            job = self.client.load_table_from_file(
                handle, self.ref(HISTORY_TABLE), job_config=config,
                job_id_prefix=f"ks_export_{self.night_id}_history_")
        job.result()


# -------------------------------------------------------------------- export


@dataclass
class Result:
    table: Table
    mode: str = "none"
    months: tuple[date, ...] = ()
    rows_read: int | None = None
    rows_in_bigquery: int | None = None
    max_load_id: int | None = None
    error: str | None = None
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None

    def record(self, night_id: str, finished_at: datetime) -> dict[str, Any]:
        return {
            "night_id": night_id,
            "table_name": self.table.destination,
            "finished_at": finished_at.isoformat(),
            "mode": self.mode,
            "months": ",".join(partition_id(m) for m in self.months) or None,
            "rows_read": self.rows_read,
            "rows_in_bigquery": self.rows_in_bigquery,
            "max_load_id": self.max_load_id,
            "status": "ok" if self.ok else "failed",
            "error": self.error,
        }


@dataclass
class Snapshot:
    """The Postgres side: a cursor inside one read-only snapshot, and a
    way to undo a failed table's statements without losing the snapshot."""

    cursor: Any
    savepoint: Callable[[], Any]


def export_table(
    table: Table,
    snap: Snapshot,
    bq: Any,
    *,
    columns: Mapping[str, Sequence[tuple[str, str, bool]]],
    watermarks: Mapping[str, int],
    today: date,
    full_night: bool,
    workdir: Path,
) -> Result:
    result = Result(table)
    try:
        with snap.savepoint():
            problems = column_differences(table, columns.get(table.source))
            if problems:
                raise ExportError("; ".join(problems))
            cur = snap.cursor
            top = max_load_id(cur, table)
            mark = watermarks.get(table.destination)
            plan = plan_table(
                table, today=today, full_night=full_night,
                exists_in_bigquery=bq.exists(table.destination), watermark=mark,
                max_load_id=top, changed_months=changed_months(cur, table, mark))
            result.reason = plan.reason
            result.max_load_id = top
            path = workdir / f"{table.dataset}.{table.name}.parquet"

            def copy_whole() -> None:
                rows = read_rows(cur, table, None)
                write_parquet(table, rows, path)
                loaded = bq.load(table, path, None)
                result.mode, result.months, result.rows_read = "full", (), len(rows)
                if loaded != len(rows):
                    raise ExportError(f"loaded {loaded} rows of {len(rows)}")

            if plan.full:
                copy_whole()
            else:
                result.mode, result.months, result.rows_read = "months", plan.months, 0
                for month in plan.months:
                    rows = read_rows(cur, table, month)
                    result.rows_read += len(rows)
                    if not rows:
                        bq.delete_partition(table, partition_id(month))
                        continue
                    write_parquet(table, rows, path)
                    loaded = bq.load(table, path, partition_id(month))
                    if loaded != len(rows):
                        raise ExportError(f"{partition_id(month)}: loaded {loaded} rows "
                                          f"of {len(rows)}")
            cur.execute(f"select count(*) from {quoted(table.schema)}.{quoted(table.name)}")
            in_postgres = int(cur.fetchone()[0])
            result.rows_in_bigquery = bq.num_rows(table.destination)
            if result.rows_in_bigquery != in_postgres and result.mode == "months":
                # A month outside tonight's set differs (a row deleted with
                # nothing written after it): replace the whole table now.
                result.reason = (f"counts differed after the monthly copy "
                                 f"({result.rows_in_bigquery} in BigQuery, {in_postgres} in "
                                 f"Postgres), so the whole table was copied")
                copy_whole()
                result.rows_in_bigquery = bq.num_rows(table.destination)
            if result.rows_in_bigquery != in_postgres:
                raise ExportError(f"BigQuery has {result.rows_in_bigquery} rows, "
                                  f"Postgres {in_postgres}")
    except Exception as exc:  # one table's failure must not stop the others
        result.error = f"{type(exc).__name__}: {exc}"[:1000]
    return result


@dataclass
class Night:
    results: list[Result] = field(default_factory=list)
    history_error: str | None = None

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if not r.ok]

    @property
    def ok(self) -> bool:
        return not self.failed and self.history_error is None


def run_export(
    snap: Snapshot,
    bq: Any,
    *,
    tables: Sequence[Table],
    today: date,
    force_full: bool,
    night_id: str,
    workdir: Path,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Night:
    night = Night()
    history = bq.history()
    watermarks = last_watermarks(history)
    done_today = copied_whole_on(history, today)
    columns = read_columns(snap.cursor)
    weekly = today.weekday() == FULL_COPY_WEEKDAY
    for table in tables:
        full_night = force_full or (weekly and table.destination not in done_today)
        night.results.append(export_table(
            table, snap, bq, columns=columns, watermarks=watermarks, today=today,
            full_night=full_night, workdir=workdir))
    finished = now()
    try:
        bq.append_history([r.record(night_id, finished) for r in night.results],
                          workdir / "export_runs.json")
    except Exception as exc:
        night.history_error = f"{type(exc).__name__}: {exc}"[:1000]
    return night


def summary_markdown(night: Night) -> str:
    lines = [
        "## BigQuery export: " + ("succeeded" if night.ok else "failed"),
        "",
        "| Table | Copy | Months | Rows read | Rows in BigQuery | Result |",
        "|---|---|---|---|---|---|",
    ]
    for r in night.results:
        months = ", ".join(partition_id(m) for m in r.months) or "all"
        result = "ok" if r.ok else f"failed: {r.error}"
        lines.append(f"| {r.table.destination} | {r.mode} ({r.reason}) | {months} | "
                     f"{'' if r.rows_read is None else r.rows_read} | "
                     f"{'' if r.rows_in_bigquery is None else r.rows_in_bigquery} | "
                     f"{result.replace('|', '/')} |")
    if night.history_error:
        lines += ["", f"The night was not recorded in {HISTORY_TABLE}: {night.history_error}"]
    return "\n".join(lines) + "\n"


def write_outputs(night: Night) -> None:
    failed = ",".join(r.table.destination for r in night.failed)
    outputs = {
        "export_ok": "true" if night.ok else "false",
        "tables_ok": str(len(night.results) - len(night.failed)),
        "tables_failed": str(len(night.failed)),
        "failed_tables": failed,
    }
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(summary_markdown(night))
    for r in night.failed:
        print(f"::warning::BigQuery export of {r.table.destination} failed: {r.error}")
    if night.history_error:
        print(f"::warning::The export was not recorded in {HISTORY_TABLE}: {night.history_error}")


def open_snapshot(url: str) -> tuple[Any, Snapshot]:
    import psycopg
    from psycopg import IsolationLevel

    conn = psycopg.connect(url, application_name="ks_bigquery_export")
    conn.isolation_level = IsolationLevel.REPEATABLE_READ
    conn.read_only = True
    tx = conn.transaction()
    tx.__enter__()
    return conn, Snapshot(cursor=conn.cursor(), savepoint=conn.transaction)


def cmd_export(args: argparse.Namespace) -> int:
    url = os.environ.get("DATABASE_URL", "").strip()
    project = os.environ.get("BQ_PROJECT", "").strip()
    location = os.environ.get("BQ_LOCATION", "US").strip() or "US"
    missing = [n for n, v in (("DATABASE_URL", url), ("BQ_PROJECT", project)) if not v]
    if missing:
        print(f"::error::Not set: {' '.join(missing)} (see docs/bigquery.md)")
        return 2
    night_id = os.environ.get("GITHUB_RUN_ID", "local") + "_" + \
        os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    today = date.fromisoformat(args.today) if args.today else datetime.now(UTC).date()
    bq = BigQuery(project, location, night_id)
    conn, snap = open_snapshot(url)
    try:
        night = run_export(snap, bq, tables=TABLES, today=today, force_full=args.full,
                           night_id=night_id, workdir=workdir)
    finally:
        conn.rollback()
        conn.close()
    write_outputs(night)
    print(f"Exported {len(night.results) - len(night.failed)} of {len(night.results)} tables")
    return 0 if night.ok else 1


# -------------------------------------------------------------------- streak


def export_failed(job: Mapping[str, Any]) -> bool | None:
    """True if the export job failed, False if it succeeded, None if it
    did not run. The job has continue-on-error, so its steps are read
    as well as its own conclusion."""
    if job.get("conclusion") in (None, "skipped", "cancelled"):
        return None
    steps = job.get("steps") or []
    return job.get("conclusion") == "failure" or any(
        s.get("conclusion") == "failure" for s in steps)


def failures_in_a_row(this_night_failed: bool, earlier: Iterable[bool | None]) -> int:
    """Nights in a row the export failed, this one included. ``earlier``
    is newest first; nights it did not run are passed over."""
    if not this_night_failed:
        return 0
    count = 1
    for failed in earlier:
        if failed is None:
            continue
        if not failed:
            break
        count += 1
    return count


def github_json(url: str, token: str) -> Any:
    request = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def earlier_exports(repo: str, run_id: str, token: str, *, lookback: int = 10,
                    fetch: Callable[[str, str], Any] = github_json) -> list[bool | None]:
    api = f"https://api.github.com/repos/{repo}/actions"
    runs = fetch(f"{api}/workflows/daily-pipeline.yml/runs?status=completed&per_page={lookback}",
                 token)["workflow_runs"]
    found: list[bool | None] = []
    for run in runs:
        if str(run["id"]) == run_id:
            continue
        jobs = fetch(f"{api}/runs/{run['id']}/jobs?per_page=50", token)["jobs"]
        export = [j for j in jobs if j.get("name") == EXPORT_JOB_NAME]
        found.append(export_failed(export[0]) if export else None)
    return found


def cmd_streak(args: argparse.Namespace) -> int:
    token = os.environ.get("GH_TOKEN", "")
    this_failed = args.outcome != "success"
    try:
        earlier = earlier_exports(args.repo, args.run_id, token)
    except Exception as exc:
        print(f"::warning::Could not read earlier runs ({type(exc).__name__}); counting this one")
        earlier = []
    count = failures_in_a_row(this_failed, earlier)
    print(f"Failed exports in a row: {count}")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"failures_in_a_row={count}\n")
            handle.write(f"open_issue={'true' if count >= ISSUE_AT else 'false'}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="copy the tables to BigQuery")
    export.add_argument("--full", action="store_true", help="replace every table whole")
    export.add_argument("--workdir", default="bq-export", help="where the Parquet files go")
    export.add_argument("--today", help="YYYY-MM-DD, for tests; default today in UTC")
    export.set_defaults(func=cmd_export)
    streak = sub.add_parser("streak", help="count failed exports in a row")
    streak.add_argument("--repo", required=True)
    streak.add_argument("--run-id", required=True)
    streak.add_argument("--outcome", required=True, help="this night's export step outcome")
    streak.set_defaults(func=cmd_streak)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
