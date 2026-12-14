"""The same-store sales models in bigquery/, built with dbt against a small
DuckDB fixture whose answers are worked out by hand below.

The models run on BigQuery in production. The few date functions that
differ between the two databases go through bigquery/macros/dates.sql;
everything else is the same SQL. Skipped where dbt-duckdb is not
installed (the scripts workflow); the bigquery workflow installs it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("dbt.adapters.duckdb")

# A DuckDB connection; duckdb is imported only where it is installed.
Connection = Any

PROJECT = Path(__file__).resolve().parent.parent / "bigquery"

FY2024_START = date(2024, 1, 1)
FY2025_START = date(2024, 12, 30)
LAST_DATE = date(2025, 3, 30)
# 4-4-5: periods 3, 6, 9 and 12 have five weeks.
PERIOD_WEEKS = (4, 4, 5) * 4

# Store 1 is established, store 2 opens inside the data, and store 3 opened
# 396 days before FY2025 starts: not comparable in FY2024 period 12 (which
# starts 360 days after it opened), comparable from FY2025 period 1.
OPEN_DATES = {1: date(2020, 1, 1), 2: date(2024, 4, 22), 3: date(2023, 12, 1)}
SALES = {1: (100.0, 110.0), 2: (80.0, 80.0), 3: (50.0, 60.0)}  # FY2024, FY2025
# Store 1 has no row for this day, so 364 days later it has no prior year
# and drops out of comparable sales on both sides.
MISSING_DAY = (1, date(2024, 1, 3))


def fiscal(day: date) -> tuple[int, int, int, int]:
    """fiscal_year, fiscal_quarter, fiscal_period, fiscal_week."""
    year, start = (2025, FY2025_START) if day >= FY2025_START else (2024, FY2024_START)
    week = (day - start).days // 7 + 1
    period, first = 1, 1
    for weeks in PERIOD_WEEKS:
        if week < first + weeks:
            break
        first += weeks
        period += 1
    return year, (period - 1) // 3 + 1, period, week


def days() -> Iterator[date]:
    day = FY2024_START
    while day <= LAST_DATE:
        yield day
        day += timedelta(days=1)


def build_fixture(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("create schema ks_marts; create schema ks_landing")
    con.execute("""create table ks_marts.dim_fiscal_date (
        calendar_date date, calendar_year integer, calendar_month integer,
        iso_day_of_week integer, fiscal_year integer, fiscal_week integer,
        fiscal_period integer, fiscal_quarter integer)""")
    con.executemany(
        "insert into ks_marts.dim_fiscal_date values (?, ?, ?, ?, ?, ?, ?, ?)",
        [(d, d.year, d.month, d.isoweekday(), fiscal(d)[0], fiscal(d)[3],
          fiscal(d)[2], fiscal(d)[1]) for d in days()])
    con.execute("""create table ks_marts.dim_store (
        store_id integer, store_name text, open_date date, close_date date)""")
    con.executemany("insert into ks_marts.dim_store values (?, ?, ?, null)",
                    [(s, f"Store {s}", opened) for s, opened in OPEN_DATES.items()])
    store_rows = []
    for d in days():
        for store, opened in OPEN_DATES.items():
            if d < opened or (store, d) == MISSING_DAY:
                continue
            store_rows.append((d, store, SALES[store][d >= FY2025_START]))
    con.execute("""create table ks_marts.store_day (
        date date, store_id integer, total_sales decimal(14, 2))""")
    con.executemany("insert into ks_marts.store_day values (?, ?, ?)", store_rows)
    con.execute("""create table ks_marts.department_day (
        date date, store_id integer, department_id integer,
        net_sales decimal(14, 2))""")
    con.executemany(
        "insert into ks_marts.department_day values (?, ?, ?, ?)",
        [(d, s, dept, sales * share) for d, s, sales in store_rows
         for dept, share in ((1, 0.25), (2, 0.75))])
    con.execute("""create table ks_landing.fact_economic_observations (
        series_id text, series_name text, date text, value double, source text)""")
    con.executemany(
        "insert into ks_landing.fact_economic_observations values (?, ?, ?, ?, 'BLS')",
        [("CUUR0000SAF11", "CPI_FOOD_AT_HOME", "2024-01-01", 300.0),
         ("CUUR0000SAF11", "CPI_FOOD_AT_HOME", "2025-01-01", 306.0),
         ("CUUR0000SA0", "CPI_URBAN", "2025-01-01", 999.0)])
    con.close()


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Connection]:
    tmp = tmp_path_factory.mktemp("bigquery")
    db = tmp / "warehouse.duckdb"
    build_fixture(db)
    env = {**os.environ, "KS_DUCKDB_PATH": str(db), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    dbt = Path(sys.executable).with_name("dbt")
    result = subprocess.run(
        [str(dbt), "build", "--target", "ci", "--project-dir", str(PROJECT),
         "--profiles-dir", str(PROJECT), "--target-path", str(tmp / "target"),
         "--log-path", str(tmp / "logs")],
        env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    con = duckdb.connect(str(db), read_only=True)
    yield con
    con.close()


def one(con: Connection, sql: str) -> tuple[Any, ...]:
    row = con.execute(sql).fetchone()
    assert row is not None
    return row


def test_comparability_is_decided_per_fiscal_period(built: Connection) -> None:
    rows = dict(built.execute("""
        select fiscal_year * 100 + fiscal_period, list(store_id order by store_id)
        from ks_analytics.stg_store_comparability where is_comparable
        group by 1""").fetchall())
    assert rows[202412] == [1]
    assert rows[202501] == [1, 3]
    assert rows[202503] == [1, 3]


def test_same_store_growth_drops_days_without_a_prior_year(
        built: Connection) -> None:
    comp, prior, total, prior_total, growth, stores = one(built, """
        select comp_sales, prior_comp_sales, total_sales, prior_total_sales,
               same_store_growth, comparable_stores
        from ks_analytics.sss_by_fiscal_period
        where fiscal_year = 2025 and fiscal_period = 1""")
    # 28 days: store 1 on 27 of them (one has no prior day), store 3 on all.
    assert comp == pytest.approx(27 * 110 + 28 * 60)
    assert prior == pytest.approx(27 * 100 + 28 * 50)
    assert growth == pytest.approx((27 * 110 + 28 * 60) / (27 * 100 + 28 * 50) - 1)
    assert stores == 2
    # Store 2 adds to total sales but had no sales a year earlier.
    assert total == pytest.approx(28 * 110 + 28 * 60 + 28 * 80)
    assert prior_total == pytest.approx(27 * 100 + 28 * 50)


def test_the_first_year_has_no_growth(built: Connection) -> None:
    rows = built.execute("""
        select same_store_growth, total_growth from ks_analytics.sss_by_fiscal_period
        where fiscal_year = 2024""").fetchall()
    assert len(rows) == 12
    assert all(row == (None, None) for row in rows)


def test_contributions_add_up_to_total_growth(built: Connection) -> None:
    for total, comp, non_comp in built.execute("""
            select total_growth, comp_contribution, non_comp_contribution
            from ks_analytics.sss_by_fiscal_period where fiscal_year = 2025""").fetchall():
        assert comp + non_comp == pytest.approx(total)


def test_department_growth_uses_the_same_rule(built: Connection) -> None:
    growth = dict(built.execute("""
        select department_id, same_store_growth from ks_analytics.sss_by_department_period
        where fiscal_year = 2025 and fiscal_period = 1""").fetchall())
    expected = (27 * 110 + 28 * 60) / (27 * 100 + 28 * 50) - 1
    assert growth == {1: pytest.approx(expected), 2: pytest.approx(expected)}


def test_food_cpi_change_sits_next_to_monthly_growth(built: Connection) -> None:
    growth, cpi_change, above, comp_days = one(built, """
        select same_store_growth, food_at_home_cpi_change, growth_above_food_cpi, comp_days
        from ks_analytics.comp_vs_food_cpi_by_month where month = date '2025-01-01'""")
    # January 2025: store 1 on 30 days (the 1st has no prior day), store 3 on 31.
    expected = (30 * 110 + 31 * 60) / (30 * 100 + 31 * 50) - 1
    assert growth == pytest.approx(expected)
    assert cpi_change == pytest.approx(306 / 300 - 1)
    assert above == pytest.approx(expected - (306 / 300 - 1))
    assert comp_days == 31


def test_a_new_store_is_measured_against_comparable_stores(
        built: Connection) -> None:
    stores, first_week = built.execute("""
        select list(distinct store_id),
               max(case when weeks_since_open = 0 then ratio_to_comparable end)
        from ks_analytics.new_store_first_weeks""").fetchone() or (None, None)
    assert stores == [2]
    # Store 2 sells 80 a day; the only comparable store in 2024 sells 100.
    assert first_week == pytest.approx(0.8)
