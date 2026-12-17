"""The nightly BigQuery export (scripts/export_bigquery.py) and its table
list (scripts/bq_tables.py), with a scripted Postgres cursor in place
of the database and an in-memory client in place of BigQuery's. The
export's own BigQuery class drives that client, so the load jobs checked
are the ones the export sends, and the client refuses a job that breaks
one of BigQuery's documented rules, as the service does.

The planning and streak tests need only the standard library. The tests
that run a whole night write real Parquet files, so they are skipped
where pyarrow is not installed (the scripts workflow); the bigquery
workflow installs it.
"""

from __future__ import annotations

import ast
import contextlib
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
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


# BigQuery's documented rules for the jobs the export sends. The stand-in
# below refuses a job that breaks one, as the service does, so a config
# the service would refuse fails these tests too.
PROJECT = "knot-shore"
# Job ids: letters, digits, underscores and dashes, at most 1,024.
JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,1024}")
# Column names: a letter or underscore, then letters, digits and
# underscores, at most 300.
COLUMN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,299}")
# Clustering: at most four top-level columns of these types.
CLUSTER_TYPES = {"DATE", "BOOL", "INT64", "NUMERIC", "STRING", "TIMESTAMP"}
MAX_CLUSTER_COLUMNS = 4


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


def test_every_table_fits_bigquery_names_and_clustering() -> None:
    for table in bq_tables.TABLES:
        assert COLUMN_NAME.fullmatch(table.name), table.source
        for column in table.columns:
            assert COLUMN_NAME.fullmatch(column.name), (table.source, column.name)
        types = {c.name: c.bq_type for c in table.columns}
        assert len(table.clustering) <= MAX_CLUSTER_COLUMNS, table.source
        assert {types[c] for c in table.clustering} <= CLUSTER_TYPES, table.source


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


def parquet_fits(arrow_type: Any, bq_type: str) -> bool:
    """Whether a Parquet column can be loaded into a BigQuery column."""
    import pyarrow as pa

    if bq_type == "NUMERIC":
        # NUMERIC holds 29 digits before the point and 9 after it.
        return (pa.types.is_decimal(arrow_type) and arrow_type.scale <= 9
                and arrow_type.precision - arrow_type.scale <= 29)
    return {
        "INT64": pa.types.is_integer, "FLOAT64": pa.types.is_floating,
        "STRING": pa.types.is_string, "DATE": pa.types.is_date32,
        "BOOL": pa.types.is_boolean,
    }[bq_type](arrow_type)


@dataclass
class FakeJob:
    output_rows: int = 0
    error: Exception | None = None

    def result(self) -> FakeJob:
        if self.error is not None:
            raise self.error
        return self


@dataclass
class FakeTable:
    rows: list[Any]
    partitioning: tuple[str, str] | None  # (type, column)
    partition_index: int | None = None

    @property
    def num_rows(self) -> int:
        return len(self.rows)


class FakeClient:
    """An in-memory BigQuery behind the export's own BigQuery class, so
    the job configs the export builds are the ones checked. Tables hold
    the rows read back from each file loaded."""

    def __init__(self, datasets: Sequence[str] = bq_tables.DATASETS) -> None:
        self.datasets = set(datasets)
        self.stored: dict[str, FakeTable] = {}
        self.loads: list[tuple[str, str | None]] = []
        self.fail_on: set[str] = set()

    @property
    def tables(self) -> dict[str, list[Any]]:
        return {name: t.rows for name, t in self.stored.items() if name != ex.HISTORY_TABLE}

    @property
    def runs(self) -> list[dict[str, Any]]:
        history = self.stored.get(ex.HISTORY_TABLE)
        return list(history.rows) if history else []

    def split(self, ref: str) -> tuple[str, str | None]:
        from google.api_core.exceptions import NotFound

        project, dataset, name = ref.split(".")
        assert project == PROJECT, ref
        if dataset not in self.datasets:
            raise NotFound(f"Not found: Dataset {project}:{dataset}")
        name, _, partition = name.partition("$")
        return f"{dataset}.{name}", partition or None

    def get_table(self, ref: str) -> FakeTable:
        from google.api_core.exceptions import NotFound

        name, _ = self.split(ref)
        if name not in self.stored:
            raise NotFound(f"Not found: Table {PROJECT}:{name}")
        return self.stored[name]

    def list_rows(self, ref: str) -> list[dict[str, Any]]:
        return list(self.get_table(ref).rows)

    def delete_table(self, ref: str, not_found_ok: bool = False) -> None:
        name, partition = self.split(ref)
        if name not in self.stored:
            assert not_found_ok
            return
        table = self.stored[name]
        if partition is None:
            del self.stored[name]
            return
        self.check_decorator(table.partitioning, partition)
        table.rows = [r for r in table.rows if not self.in_partition(table, r, partition)]

    @staticmethod
    def check_decorator(partitioning: tuple[str, str] | None, partition: str) -> None:
        from google.api_core.exceptions import BadRequest

        if partitioning is None or partitioning[0] != "MONTH":
            raise BadRequest("A partition decorator needs a table partitioned by month")
        if not re.fullmatch(r"\d{4}(0[1-9]|1[0-2])", partition):
            raise BadRequest(f"Invalid partition decorator {partition}; months are YYYYMM")

    @staticmethod
    def in_partition(table: FakeTable, row: Any, partition: str) -> bool:
        assert table.partition_index is not None
        return bool(ex.partition_id(row[table.partition_index]) == partition)

    def load_table_from_file(self, handle: Any, destination: str, *, job_config: Any,
                             job_id_prefix: str) -> FakeJob:
        job_id = job_id_prefix + "0123456789abcdef"
        try:
            assert JOB_ID.fullmatch(job_id), f"invalid job id {job_id}"
            name, partition = self.split(destination)
            rows, partitioning, index = self.check_load(handle, name, partition, job_config)
        except Exception as exc:
            return FakeJob(error=exc)
        if name in self.fail_on:
            return FakeJob(error=RuntimeError("load job failed"))
        table = self.stored.get(name)
        append = job_config.write_disposition == "WRITE_APPEND"
        if table is not None and append:
            table.rows.extend(rows)
        elif table is not None and partition is not None:
            table.rows = [r for r in table.rows
                          if not self.in_partition(table, r, partition)] + rows
        else:
            self.stored[name] = FakeTable(rows, partitioning, index)
        if name != ex.HISTORY_TABLE:
            self.loads.append((name, partition))
        return FakeJob(output_rows=len(rows))

    def check_load(self, handle: Any, name: str, partition: str | None,
                   config: Any) -> tuple[list[Any], tuple[str, str] | None, int | None]:
        from google.api_core.exceptions import BadRequest

        schema = config.schema
        if schema and config.decimal_target_types:
            raise BadRequest("Cannot specify both decimal target types and schema.")
        assert schema, "every load names its schema"
        names = [f.name for f in schema]
        for field_ in schema:
            if not COLUMN_NAME.fullmatch(field_.name):
                raise BadRequest(f"Invalid field name {field_.name!r}")
        if config.time_partitioning and config.range_partitioning:
            raise BadRequest("Only one of time and range partitioning may be set")
        partitioning = None
        if config.time_partitioning:
            tp = config.time_partitioning
            partitioning = (tp.type_, tp.field)
            if tp.field not in names:
                raise BadRequest(f"The partitioning column {tp.field} is not in the schema")
        clustering = config.clustering_fields or []
        if len(clustering) > MAX_CLUSTER_COLUMNS:
            raise BadRequest(f"Too many clustering fields: {len(clustering)}")
        types = {f.name: f.field_type for f in schema}
        for column in clustering:
            if types.get(column) not in CLUSTER_TYPES:
                raise BadRequest(f"Clustering column {column} is missing or not clusterable")
        existing = self.stored.get(name)
        if existing is not None and partitioning != existing.partitioning:
            raise BadRequest("Incompatible table partitioning specification")
        if partition is not None:
            if existing is None:
                raise BadRequest("A partition decorator needs an existing table")
            self.check_decorator(partitioning, partition)
        rows = self.read_rows(handle, config, schema)
        required = [i for i, f in enumerate(schema) if f.mode == "REQUIRED"]
        for row in rows:
            values = list(row.values()) if isinstance(row, dict) else row
            for i in required:
                if values[i] is None:
                    raise BadRequest(f"Required field {names[i]} cannot be null")
        index = names.index(partitioning[1]) if partitioning else None
        if partition is not None:
            table = FakeTable([], partitioning, index)
            outside = [r for r in rows if not self.in_partition(table, r, partition)]
            if outside:
                raise BadRequest(f"{len(outside)} rows are outside partition {partition}")
        return rows, partitioning, index

    @staticmethod
    def read_rows(handle: Any, config: Any, schema: Sequence[Any]) -> list[Any]:
        from google.api_core.exceptions import BadRequest

        names = [f.name for f in schema]
        if config.source_format == "NEWLINE_DELIMITED_JSON":
            rows = []
            for line in handle.read().decode("utf-8").splitlines():
                record = json.loads(line)
                if set(record) - set(names):
                    raise BadRequest(f"No such field: {sorted(set(record) - set(names))}")
                row = {}
                for f in schema:
                    value = record.get(f.name)
                    if value is not None and f.field_type == "TIMESTAMP":
                        value = datetime.fromisoformat(value)
                    row[f.name] = value
                rows.append(row)
            return rows
        assert config.source_format == "PARQUET", config.source_format
        import pyarrow.parquet as pq

        data = pq.read_table(handle)
        if data.schema.names != names:
            raise BadRequest(f"Parquet columns {data.schema.names} do not match {names}")
        for f, arrow_field in zip(schema, data.schema, strict=True):
            if not parquet_fits(arrow_field.type, f.field_type):
                raise BadRequest(f"{f.name}: Parquet {arrow_field.type} cannot load into "
                                 f"{f.field_type}")
        return [tuple(r.values()) for r in data.to_pylist()]


def snapshot(cursor: FakeCursor) -> ex.Snapshot:
    @contextlib.contextmanager
    def savepoint() -> Iterator[None]:
        yield

    return ex.Snapshot(cursor=cursor, savepoint=savepoint)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    pytest.importorskip("pyarrow")
    bigquery = pytest.importorskip("google.cloud.bigquery")
    fake = FakeClient()
    monkeypatch.setattr(bigquery, "Client", lambda project, location: fake)
    return fake


@pytest.fixture
def world(client: FakeClient, tmp_path: Path) -> Iterator[tuple[FakeCursor, FakeClient, Path]]:
    from decimal import Decimal

    rows = [(date(2026, m, d), s, Decimal("100.50"), 1) for m in (9, 10, 11, 12)
            for d in (1, 2) for s in (1, 2)]
    cursor = FakeCursor({DAILY: rows, SMALL: [(1, "One"), (2, None)]})
    yield cursor, client, tmp_path


def night(world: tuple[FakeCursor, FakeClient, Path], today: date, *,
          full: bool = False, tables: Sequence[Table] = (DAILY, SMALL)) -> ex.Night:
    cursor, _, workdir = world
    return ex.run_export(snapshot(cursor), ex.BigQuery(PROJECT, "US", "4993_1"),
                         tables=tables, today=today, force_full=full, night_id="n",
                         workdir=workdir, now=lambda: datetime.combine(today, time(11), UTC))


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
    _, bq, _ = world
    # bq_tables.py expects a column the database does not have.
    drifted = Table(SMALL.source, SMALL.dataset, (*SMALL.columns, Column("note", "text")))
    result = night(world, date(2026, 12, 10), tables=[DAILY, drifted])
    assert [r.table.destination for r in result.failed] == ["ks_marts.dim_store"]
    assert "marts.dim_store.note is missing from the database" in (result.failed[0].error or "")
    assert "ks_marts.dim_store" not in bq.tables


def test_a_landing_load_names_the_schema_and_not_the_decimal_types(client: FakeClient) -> None:
    """BigQuery refuses a load job that sets both (run 44 of the daily
    pipeline). The schema stays: it types every column, NUMERIC included,
    and decimal_target_types only applies when the schema is detected."""
    for table in (DAILY, *bq_tables.TABLES):
        config = ex.load_config(table)
        assert config.decimal_target_types is None, table.source
        assert [(f.name, f.field_type) for f in config.schema] == [
            (c.name, c.bq_type) for c in table.columns]
    assert str(ex.arrow_schema(DAILY).field("total_sales").type) == "decimal128(38, 9)"


def test_a_missing_dataset_fails_only_its_tables_and_is_recorded(world: Any) -> None:
    _, bq, _ = world
    bq.datasets.discard("ks_marts")
    result = night(world, date(2026, 12, 10))
    assert [r.error for r in result.failed] == [
        "NotFound: 404 Not found: Dataset knot-shore:ks_marts"] * 2
    assert result.history_error is None
    assert [r["status"] for r in bq.runs] == ["failed", "failed"]


def load(client: FakeClient, tmp_path: Path, table: Table, rows: list[tuple[Any, ...]],
         partition: str | None = None, file_table: Table | None = None,
         **settings: Any) -> int:
    """One load job with the export's own config, changed by settings.
    The file is written for file_table where that is given."""
    path = tmp_path / "rows.parquet"
    ex.write_parquet(file_table or table, rows, path)
    config = ex.load_config(table)
    for key, value in settings.items():
        setattr(config, key, value)
    destination = f"{PROJECT}.{table.destination}" + (f"${partition}" if partition else "")
    with path.open("rb") as handle:
        job = client.load_table_from_file(handle, destination, job_config=config,
                                          job_id_prefix="ks_export_4993_1_")
    return int(job.result().output_rows)


def test_the_stand_in_refuses_what_bigquery_refuses(client: FakeClient,
                                                    tmp_path: Path) -> None:
    """Each job here is one the service refuses; the export's own jobs
    must not be. If the stand-in accepted one, the end-to-end tests could
    pass on a config the service rejects, as they did before run 44."""
    from decimal import Decimal

    from google.api_core.exceptions import BadRequest, NotFound
    from google.cloud import bigquery

    december = [(date(2026, 12, 1), 1, Decimal("1.00"), 1)]
    assert load(client, tmp_path, DAILY, december) == 1
    assert load(client, tmp_path, DAILY, december, partition="202612") == 1

    wide = Table("marts.wide", "ks_marts", tuple(
        Column(n, "integer", nullable=False) for n in ("d1", "a", "b", "c", "e")) +
        (Column("date", "date", nullable=False),),
        partition_column="date", clustering=("d1", "a", "b", "c", "e"))
    nullable_sales = Table(DAILY.source, DAILY.dataset, tuple(
        Column(c.name, c.pg_type, nullable=c.name == "total_sales") for c in DAILY.columns),
        partition_column="date", clustering=("store_id",))
    floaty = Table("marts.floaty", "ks_marts",
                   (Column("date", "date"), Column("x", "double precision")),
                   partition_column="date", clustering=("x",))
    refused: list[tuple[str, Any]] = [
        ("decimal target types",
         lambda: load(client, tmp_path, DAILY, december, decimal_target_types=["NUMERIC"])),
        ("Too many clustering fields",
         lambda: load(client, tmp_path, wide, [(1, 1, 1, 1, 1, date(2026, 12, 1))])),
        ("not clusterable",
         lambda: load(client, tmp_path, floaty, [(date(2026, 12, 1), 1.5)])),
        ("outside partition 202611",
         lambda: load(client, tmp_path, DAILY, december, partition="202611")),
        ("months are YYYYMM",
         lambda: load(client, tmp_path, DAILY, december, partition="20261201")),
        ("Incompatible table partitioning",
         lambda: load(client, tmp_path, DAILY, december, time_partitioning=None)),
        ("Incompatible table partitioning",
         lambda: load(client, tmp_path, DAILY, december,
                      time_partitioning=bigquery.TimePartitioning(type_="DAY", field="date"))),
        ("Required field total_sales",
         lambda: load(client, tmp_path, DAILY, [(date(2026, 12, 1), 1, None, 1)],
                      file_table=nullable_sales)),
    ]
    for message, job in refused:
        with pytest.raises(BadRequest, match=message):
            job()

    wider = Table("marts.store_day", "ks_marts", (
        Column("date", "date", nullable=False), Column("store_id", "integer", nullable=False),
        Column("total_sales", "numeric(38, 12)", nullable=False),
        Column("load_id", "bigint", nullable=False)))
    path = tmp_path / "wider.parquet"
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(pa.table({"date": [date(2026, 12, 1)], "store_id": [1],
                             "total_sales": pa.array([Decimal("1")], pa.decimal128(38, 12)),
                             "load_id": [1]}), path)
    with path.open("rb") as handle, pytest.raises(BadRequest, match="cannot load into NUMERIC"):
        client.load_table_from_file(handle, f"{PROJECT}.{wider.destination}",
                                    job_config=ex.load_config(DAILY),
                                    job_id_prefix="ks_export_4993_1_").result()
    with pytest.raises(NotFound, match="Dataset knot-shore:ks_nowhere"):
        client.get_table(f"{PROJECT}.ks_nowhere.t")
    assert client.tables["ks_marts.store_day"] == december
