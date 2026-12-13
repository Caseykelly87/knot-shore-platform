"""The nightly BigQuery export (scripts/export_bigquery.py) and its table
list (scripts/bq_tables.py), with a scripted Postgres cursor and an
in-memory BigQuery in place of the real ones.

The planning and streak tests need only the standard library. The tests
that run a whole night write real Parquet files, so they are skipped
where pyarrow is not installed (the scripts workflow); the bigquery
workflow installs it.
"""

from __future__ import annotations

import ast
import contextlib
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import bq_tables
import export_bigquery as ex
import pytest
from bq_tables import Column, Table

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

DAILY = Table(
    "marts.store_day", "ks_marts",
    (Column("date", "date", nullable=False), Column("store_id", "integer", nullable=False),
     Column("total_sales", "numeric(14, 2)", nullable=False),
     Column("load_id", "bigint", nullable=False)),
    partition_column="date", clustering=("store_id",))
SMALL = Table(
    "marts.dim_store", "ks_marts",
    (Column("store_id", "integer"), Column("store_name", "text")))


# --------------------------------------------------------------- table list


def test_every_table_has_one_destination_and_known_types() -> None:
    destinations = [t.destination for t in bq_tables.TABLES]
    assert len(destinations) == len(set(destinations)) == 21
    for table in bq_tables.TABLES:
        assert table.dataset in bq_tables.DATASETS
        assert {c.bq_type for c in table.columns} <= {
            "INT64", "FLOAT64", "STRING", "DATE", "BOOL", "NUMERIC"}
        names = table.column_names
        assert len(names) == len(set(names)), table.source
        if table.partition_column is not None:
            assert table.partition_column in names
            assert "load_id" in names, f"{table.source} is partitioned but has no load_id"
            assert set(table.clustering) <= set(names)


def test_numeric_with_too_many_decimals_is_refused() -> None:
    assert Column("x", "numeric(20, 6)").bq_type == "NUMERIC"
    with pytest.raises(ValueError, match="decimal places"):
        _ = Column("x", "numeric(30, 12)").bq_type


def test_the_export_never_runs_a_query() -> None:
    """Loads and metadata reads are free; a query is billed by bytes
    scanned. The export stays free by never calling one."""
    tree = ast.parse((SCRIPTS / "export_bigquery.py").read_text(encoding="utf-8"))
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not called & {"query", "query_and_wait", "query_rows"}


# ----------------------------------------------------------------- planning


def plan(table: Table = DAILY, **kwargs: Any) -> ex.Plan:
    args: dict[str, Any] = {
        "today": date(2026, 12, 13), "full_night": False, "exists_in_bigquery": True,
        "watermark": 40, "max_load_id": 41, "changed_months": [date(2026, 12, 12)]}
    args.update(kwargs)
    return ex.plan_table(table, **args)


def test_a_normal_night_rewrites_the_current_and_previous_month() -> None:
    assert plan() == ex.Plan(full=False, months=(date(2026, 11, 1), date(2026, 12, 1)),
                             reason="changed months")


def test_an_older_changed_month_is_rewritten_too() -> None:
    result = plan(today=date(2026, 1, 5), changed_months=[date(2025, 6, 30)])
    assert result.months == (date(2025, 6, 1), date(2025, 12, 1), date(2026, 1, 1))


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"full_night": True}, "weekly full copy"),
    ({"exists_in_bigquery": False}, "not in BigQuery yet"),
    ({"watermark": None}, "no load_id exported before"),
    ({"max_load_id": 7}, "load ids went back (7 < 40)"),
    ({"changed_months": [date(2026, m, 1) for m in range(1, 8)]}, "9 months changed"),
])
def test_when_the_whole_table_is_copied(kwargs: dict[str, Any], reason: str) -> None:
    assert plan(**kwargs) == ex.Plan(full=True, reason=reason)


def test_a_small_table_is_always_copied_whole() -> None:
    assert plan(SMALL).full


def test_the_watermark_is_the_highest_successful_load_id() -> None:
    history: list[dict[str, Any]] = [
        {"table_name": "ks_marts.store_day", "status": "ok", "max_load_id": 40},
        {"table_name": "ks_marts.store_day", "status": "failed", "max_load_id": 44},
        {"table_name": "ks_marts.store_day", "status": "ok", "max_load_id": 38},
        {"table_name": "ks_marts.dim_store", "status": "ok", "max_load_id": None},
    ]
    assert ex.last_watermarks(history) == {"ks_marts.store_day": 40}


def test_column_drift_names_the_column() -> None:
    good = [(c.name, c.pg_type, c.nullable) for c in DAILY.columns]
    assert ex.column_differences(DAILY, good) == []
    assert ex.column_differences(DAILY, None) == [
        "marts.store_day is not in the database, or the export role cannot read it"]
    assert ex.column_differences(DAILY, [*good, ("note", "text", True)]) == [
        "marts.store_day.note is new in the database (add it to bq_tables.py)"]
    retyped = [*good[:2], ("total_sales", "double precision", False), good[3]]
    assert ex.column_differences(DAILY, retyped) == [
        "marts.store_day.total_sales is ('double precision', False) in the database, "
        "('numeric(14, 2)', False) in bq_tables.py"]
    assert ex.column_differences(DAILY, list(reversed(good))) == [
        "marts.store_day: the columns are in another order"]


def test_the_month_filter_is_a_half_open_range() -> None:
    sql = ex.select_sql(DAILY, date(2026, 11, 1))
    assert sql.endswith("""where "date" >= %(start)s """
                        """and "date" < %(start)s::date + interval '1 month'""")
    assert ex.select_sql(SMALL, None) == 'select "store_id", "store_name" from "marts"."dim_store"'


# ------------------------------------------------------------------- streak


def test_the_streak_counts_failed_nights_and_skips_nights_without_an_export() -> None:
    assert ex.failures_in_a_row(False, [True, True]) == 0
    assert ex.failures_in_a_row(True, [True, None, True, False, True]) == 3
    assert ex.failures_in_a_row(True, []) == 1


def test_a_failed_step_counts_although_the_job_continues_on_error() -> None:
    assert ex.export_failed({"conclusion": "success", "steps": [
        {"conclusion": "success"}, {"conclusion": "failure"}]}) is True
    assert ex.export_failed({"conclusion": "success", "steps": []}) is False
    assert ex.export_failed({"conclusion": "skipped"}) is None


def test_earlier_exports_reads_each_run_except_this_one() -> None:
    api = "https://api.github.com/repos/o/r/actions"
    answers = {
        f"{api}/workflows/daily-pipeline.yml/runs?status=completed&per_page=10":
            {"workflow_runs": [{"id": 9}, {"id": 8}, {"id": 7}]},
        f"{api}/runs/8/jobs?per_page=50": {"jobs": [
            {"name": "load", "conclusion": "success"},
            {"name": "Export to BigQuery", "conclusion": "success",
             "steps": [{"conclusion": "failure"}]}]},
        f"{api}/runs/7/jobs?per_page=50": {"jobs": [{"name": "load", "conclusion": "failure"}]},
    }
    seen: list[str] = []

    def fetch(url: str, token: str) -> Any:
        assert token == "t"
        seen.append(url)
        return answers[url]

    assert ex.earlier_exports("o/r", "9", "t", fetch=fetch) == [True, None]
    assert f"{api}/runs/9/jobs?per_page=50" not in seen


# ------------------------------------------------------- a night, end to end


class FakeCursor:
    """Answers the statements the export sends, from rows held per table."""

    def __init__(self, tables: dict[Table, list[tuple[Any, ...]]]) -> None:
        self.tables = tables
        self.result: list[tuple[Any, ...]] = []

    def table(self, sql: str) -> Table:
        match = re.search(r'from "(\w+)"\."(\w+)"', sql)
        assert match, sql
        source = f"{match[1]}.{match[2]}"
        return next(t for t in self.tables if t.source == source)

    def execute(self, sql: str, params: dict[str, Any] | None = None) -> None:
        params = params or {}
        if sql == ex.COLUMNS_SQL:
            self.result = [(t.source, c.name, c.pg_type, c.nullable)
                           for t in self.tables for c in t.columns]
            return
        table = self.table(sql)
        rows = self.tables[table]
        names = table.column_names
        if sql.startswith("select max(load_id)"):
            ids = [r[names.index("load_id")] for r in rows]
            self.result = [(max(ids) if ids else None,)]
        elif sql.startswith("select distinct date_trunc"):
            months = {r[0].replace(day=1) for r in rows
                      if r[names.index("load_id")] > params["mark"]}
            self.result = [(m,) for m in months]
        elif sql.startswith("select count(*)"):
            self.result = [(len(rows),)]
        elif "start" in params:
            start = params["start"]
            self.result = [r for r in rows if r[0].replace(day=1) == start]
        else:
            self.result = list(rows)

    def fetchone(self) -> tuple[Any, ...]:
        return self.result[0]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.result


class FakeBigQuery:
    """Tables as lists of rows read back from the Parquet files loaded."""

    def __init__(self) -> None:
        self.tables: dict[str, list[tuple[Any, ...]]] = {}
        self.runs: list[dict[str, Any]] = []
        self.loads: list[tuple[str, str | None]] = []
        self.fail_on: set[str] = set()

    def exists(self, destination: str) -> bool:
        return destination in self.tables

    def num_rows(self, destination: str) -> int:
        return len(self.tables[destination])

    def load(self, table: Table, path: Path, partition: str | None) -> int:
        import pyarrow.parquet as pq

        if table.destination in self.fail_on:
            raise RuntimeError("load job failed")
        rows = [tuple(r.values()) for r in pq.read_table(path).to_pylist()]
        self.loads.append((table.destination, partition))
        if partition is None:
            self.tables[table.destination] = rows
        else:
            kept = [r for r in self.tables.get(table.destination, [])
                    if ex.partition_id(r[0]) != partition]
            self.tables[table.destination] = kept + rows
        return len(rows)

    def delete_partition(self, table: Table, partition: str) -> None:
        self.tables[table.destination] = [
            r for r in self.tables[table.destination] if ex.partition_id(r[0]) != partition]

    def history(self) -> list[dict[str, Any]]:
        return list(self.runs)

    def append_history(self, records: Sequence[dict[str, Any]], path: Path) -> None:
        self.runs.extend(records)


def snapshot(cursor: FakeCursor) -> ex.Snapshot:
    @contextlib.contextmanager
    def savepoint() -> Iterator[None]:
        yield

    return ex.Snapshot(cursor=cursor, savepoint=savepoint)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[FakeCursor, FakeBigQuery, Path]]:
    pytest.importorskip("pyarrow")
    from decimal import Decimal

    rows = [(date(2026, m, d), s, Decimal("100.50"), 1) for m in (9, 10, 11, 12)
            for d in (1, 2) for s in (1, 2)]
    cursor = FakeCursor({DAILY: rows, SMALL: [(1, "One"), (2, None)]})
    yield cursor, FakeBigQuery(), tmp_path


def night(world: tuple[FakeCursor, FakeBigQuery, Path], today: date, *,
          full: bool = False) -> ex.Night:
    cursor, bq, workdir = world
    return ex.run_export(snapshot(cursor), bq, tables=[DAILY, SMALL], today=today,
                         force_full=full, night_id="n", workdir=workdir,
                         now=lambda: datetime.combine(today, time(11), UTC))


def test_the_first_night_copies_everything_and_records_it(world: Any) -> None:
    cursor, bq, _ = world
    result = night(world, date(2026, 12, 10))  # a Thursday
    assert result.ok
    assert bq.tables["ks_marts.store_day"] == cursor.tables[DAILY]
    assert bq.tables["ks_marts.dim_store"] == [(1, "One"), (2, None)]
    assert [(r["table_name"], r["mode"], r["rows_in_bigquery"], r["max_load_id"], r["status"])
            for r in bq.runs] == [("ks_marts.store_day", "full", 16, 1, "ok"),
                                  ("ks_marts.dim_store", "full", 2, None, "ok")]


def test_a_later_night_rewrites_only_the_changed_months(world: Any) -> None:
    cursor, bq, _ = world
    night(world, date(2026, 12, 10))
    from decimal import Decimal

    rows = cursor.tables[DAILY]
    # The ETL reloads a day in September and adds a day in December.
    rows[0] = (date(2026, 9, 1), 1, Decimal("99.00"), 2)
    rows.append((date(2026, 12, 3), 1, Decimal("7.25"), 2))
    bq.loads.clear()
    result = night(world, date(2026, 12, 11))
    assert result.ok
    assert bq.loads == [("ks_marts.store_day", "202609"), ("ks_marts.store_day", "202611"),
                        ("ks_marts.store_day", "202612"), ("ks_marts.dim_store", None)]
    assert sorted(bq.tables["ks_marts.store_day"]) == sorted(rows)
    assert bq.runs[-2]["months"] == "202609,202611,202612"
    assert bq.runs[-2]["max_load_id"] == 2


def test_a_deleted_month_is_caught_by_the_row_count(world: Any) -> None:
    cursor, bq, _ = world
    night(world, date(2026, 12, 10))
    cursor.tables[DAILY] = [r for r in cursor.tables[DAILY] if r[0].month != 9]
    result = night(world, date(2026, 12, 11))
    assert result.ok
    store_day = result.results[0]
    assert store_day.mode == "full"
    assert store_day.reason.startswith("counts differed after the monthly copy (16 in BigQuery")
    assert len(bq.tables["ks_marts.store_day"]) == 12


def test_sunday_copies_everything(world: Any) -> None:
    _, bq, _ = world
    night(world, date(2026, 12, 10))
    result = night(world, date(2026, 12, 13))
    assert [r.reason for r in result.results] == ["weekly full copy",
                                                  "small table, replaced every night"]


def test_a_second_run_on_sunday_copies_only_the_changed_months(world: Any) -> None:
    night(world, date(2026, 12, 10))
    night(world, date(2026, 12, 13))
    again = night(world, date(2026, 12, 13))
    assert [(r.mode, r.reason) for r in again.results] == [
        ("months", "changed months"), ("full", "small table, replaced every night")]


def test_whole_copies_are_read_from_history_by_utc_day() -> None:
    rows: list[dict[str, Any]] = [
        {"table_name": "a", "status": "ok", "mode": "full",
         "finished_at": datetime(2026, 12, 13, 23, 30, tzinfo=UTC)},
        {"table_name": "b", "status": "ok", "mode": "full",
         "finished_at": "2026-12-13T11:00:00+00:00"},
        {"table_name": "c", "status": "failed", "mode": "full",
         "finished_at": "2026-12-13T11:00:00+00:00"},
        {"table_name": "d", "status": "ok", "mode": "months",
         "finished_at": "2026-12-13T11:00:00+00:00"},
        {"table_name": "e", "status": "ok", "mode": "full",
         "finished_at": "2026-12-12T23:59:00+00:00"},
    ]
    assert ex.copied_whole_on(rows, date(2026, 12, 13)) == {"a", "b"}


def test_one_failed_table_does_not_stop_the_others(world: Any) -> None:
    _, bq, _ = world
    bq.fail_on.add("ks_marts.store_day")
    result = night(world, date(2026, 12, 10))
    assert not result.ok
    assert [r.table.destination for r in result.failed] == ["ks_marts.store_day"]
    assert result.failed[0].error == "RuntimeError: load job failed"
    assert "ks_marts.dim_store" in bq.tables
    assert [r["status"] for r in bq.runs] == ["failed", "ok"]
    summary = ex.summary_markdown(result)
    assert summary.startswith("## BigQuery export: failed\n")
    assert "| ks_marts.store_day | none" in summary


def test_column_drift_stops_only_that_table(world: Any) -> None:
    cursor, bq, workdir = world
    # bq_tables.py expects a column the database does not have.
    drifted = Table(SMALL.source, SMALL.dataset, (*SMALL.columns, Column("note", "text")))
    result = ex.run_export(
        snapshot(cursor), bq, tables=[DAILY, drifted], today=date(2026, 12, 10),
        force_full=False, night_id="n", workdir=workdir)
    assert [r.table.destination for r in result.failed] == ["ks_marts.dim_store"]
    assert "marts.dim_store.note is missing from the database" in (result.failed[0].error or "")
    assert "ks_marts.dim_store" not in bq.tables
