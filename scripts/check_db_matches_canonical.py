#!/usr/bin/env python3
"""Check that the Postgres landing tables hold the canonical files exactly.

For each folder given, reads the store, department and flag parquet
files, takes their date window, and compares it with the same window in
``grocery.store_daily_metrics``, ``grocery.department_daily_metrics`` and
``grocery.anomaly_flags`` read back ``ORDER BY date, line_no``: same
rows, same order, same values to the bit. This is the comparison the
ETL's own database tests make (``assert_database_equals_canonical`` in
its ``tests/test_grocery_load_postgres.py``); the ETL ships no command
for it, so the platform runs this copy against the stack's database.

Dates after the files' window (the stack's incremental days) are not
compared. Run it with the ETL's Python environment and ``DATABASE_URL``
set; ``ETL_DIR`` points at the ETL code (default: services/etl). Exits 0
when every table matches in every folder, 1 otherwise, naming the table
and the first difference.

    python scripts/check_db_matches_canonical.py /data/canonical /data/committed-canonical
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ETL_DIR = Path(os.environ.get("ETL_DIR") or REPO_ROOT / "services" / "etl").resolve()
sys.path.insert(0, str(ETL_DIR))

import pandas as pd  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from src.db import DatabaseUrlError, database_url_from_env  # noqa: E402
from src.schemas import (  # noqa: E402
    ANOMALY_FLAG_COLUMNS,
    DEPARTMENT_DAILY_METRICS_COLUMNS,
    STORE_DAILY_METRICS_COLUMNS,
)

TABLES = (
    ("store_daily_metrics", "store_daily_metrics.parquet", STORE_DAILY_METRICS_COLUMNS),
    ("department_daily_metrics", "department_daily_metrics.parquet",
     DEPARTMENT_DAILY_METRICS_COLUMNS),
    ("anomaly_flags", "anomaly_flags.parquet", ANOMALY_FLAG_COLUMNS),
)
TEXT_COLUMNS = ("date", "rule_id", "severity_level")


def _database_rows(conn, table: str, columns: tuple[str, ...], start, end) -> pd.DataFrame:
    rows = conn.execute(text(
        f"SELECT {', '.join(columns)} FROM grocery.{table} "
        "WHERE date BETWEEN :s AND :e ORDER BY date, line_no"
    ), {"s": start, "e": end}).fetchall()
    df = pd.DataFrame(rows, columns=list(columns))
    for column in df.columns:
        if column not in TEXT_COLUMNS:
            df[column] = pd.to_numeric(df[column])
    return df


def check_folder(conn, folder: Path) -> list[str]:
    failures: list[str] = []
    store = pd.read_parquet(folder / "store_daily_metrics.parquet")
    start, end = min(store["date"]), max(store["date"])
    for table, filename, columns in TABLES:
        expected = pd.read_parquet(folder / filename)
        expected = expected[(expected["date"] >= start) & (expected["date"] <= end)]
        expected = expected.reset_index(drop=True)
        actual = _database_rows(conn, table, columns, start, end)
        try:
            pd.testing.assert_frame_equal(
                actual, expected, check_dtype=False, check_exact=True, obj=f"grocery.{table}",
            )
        except AssertionError as exc:
            first = " ".join(str(exc).split())[:400]
            failures.append(f"{folder}: grocery.{table} differs from {filename}: {first}")
            continue
        print(f"  ok  grocery.{table} {start}..{end}: {len(actual):,} rows equal "
              f"{folder / filename}")
    return failures


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: check_db_matches_canonical.py CANONICAL_DIR [CANONICAL_DIR ...]",
              file=sys.stderr)
        return 2
    try:
        engine = create_engine(database_url_from_env())
    except DatabaseUrlError as exc:
        print(f"FAILED: {exc}")
        return 1
    failures: list[str] = []
    try:
        with engine.connect() as conn:
            for name in argv:
                folder = Path(name)
                if not (folder / "store_daily_metrics.parquet").is_file():
                    failures.append(f"{folder}: no store_daily_metrics.parquet")
                    continue
                failures += check_folder(conn, folder)
    except SQLAlchemyError as exc:
        failures.append(f"database query failed ({type(exc).__name__})")
    finally:
        engine.dispose()
    if failures:
        print("Database check FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("The database's frozen window equals the canonical files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
