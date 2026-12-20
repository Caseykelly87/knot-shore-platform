"""The migrations are read statement by statement. A column added later
with ALTER TABLE ... ADD COLUMN belongs to its table, after the columns
before it; a column renamed with ALTER TABLE ... RENAME COLUMN keeps its
place and type under the new name; an UPDATE changes rows, not columns.
Any other ALTER, DROP or RENAME still fails the check, so a migration
that changes a column cannot slip past it."""

from __future__ import annotations

from pathlib import Path

import check_schema_contract as contract
import pytest

CREATE = '''
from alembic import op

def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS ops.pipeline_runs (
            run_id BIGSERIAL PRIMARY KEY,
            status TEXT NOT NULL,
            detail TEXT
        )
    """)
'''


def migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *later: str) -> None:
    (tmp_path / "0001_create.py").write_text(CREATE, encoding="utf-8")
    for n, sql in enumerate(later, start=2):
        body = f"from alembic import op\n\ndef upgrade() -> None:\n    op.execute({sql!r})\n"
        (tmp_path / f"000{n}_later.py").write_text(body, encoding="utf-8")
    monkeypatch.setattr(contract, "MIGRATIONS", tmp_path)


def test_an_added_column_is_appended_to_its_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch,
               "ALTER TABLE ops.pipeline_runs ADD COLUMN IF NOT EXISTS trigger TEXT "
               "CONSTRAINT pipeline_runs_trigger_check CHECK (trigger ~ '^[a-z0-9_-]{1,32}$')")
    table = contract.etl_tables()["ops.pipeline_runs"]
    assert [c.name for c in table.columns] == ["run_id", "status", "detail", "trigger"]
    trigger = table.column("trigger")
    assert trigger is not None and trigger.type == "text" and trigger.nullable


def test_an_added_not_null_column_is_not_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch,
               "ALTER TABLE ops.pipeline_runs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    column = contract.etl_tables()["ops.pipeline_runs"].column("attempts")
    assert column is not None and column.type == "integer" and not column.nullable


def test_a_column_added_to_an_unknown_table_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, "ALTER TABLE ops.nothing ADD COLUMN x TEXT")
    with pytest.raises(ValueError, match="ops.nothing"):
        contract.etl_tables()


@pytest.mark.parametrize("sql", [
    "ALTER TABLE ops.pipeline_runs DROP COLUMN detail",
    "ALTER TABLE ops.pipeline_runs RENAME TO runs",
    "ALTER TABLE ops.pipeline_runs ALTER COLUMN detail SET NOT NULL",
    "ALTER TABLE ops.pipeline_runs ADD COLUMN a TEXT, ADD COLUMN b TEXT",
])
def test_any_other_change_is_not_understood(
    sql: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, sql)
    with pytest.raises(ValueError, match="not understood"):
        contract.etl_tables()


def test_a_renamed_column_keeps_its_place_and_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, "ALTER TABLE ops.pipeline_runs RENAME COLUMN status TO state")
    table = contract.etl_tables()["ops.pipeline_runs"]
    assert [c.name for c in table.columns] == ["run_id", "state", "detail"]
    state = table.column("state")
    assert state is not None and state.type == "text" and not state.nullable


def test_renaming_a_column_the_table_does_not_have_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, "ALTER TABLE ops.pipeline_runs RENAME COLUMN nope TO yes")
    with pytest.raises(ValueError, match="ops.pipeline_runs.nope"):
        contract.etl_tables()


def test_an_update_changes_rows_not_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, "UPDATE ops.pipeline_runs SET detail = NULL")
    table = contract.etl_tables()["ops.pipeline_runs"]
    assert [c.name for c in table.columns] == ["run_id", "status", "detail"]


def test_the_chain_migration_reads_as_the_api_declares_dim_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "0001_create.py").write_text(
        'from alembic import op\n\ndef upgrade() -> None:\n    op.execute("""\n'
        "        CREATE TABLE grocery.dim_stores (\n"
        "            store_id INTEGER PRIMARY KEY,\n"
        "            address TEXT,\n"
        "            open_date DATE\n"
        '        )\n    """)\n', encoding="utf-8")
    body = (
        "from alembic import op\n\ndef upgrade() -> None:\n"
        "    op.execute('ALTER TABLE grocery.dim_stores RENAME COLUMN address TO street')\n"
        "    op.execute('UPDATE grocery.dim_stores SET street = NULL')\n"
        "    op.execute('ALTER TABLE grocery.dim_stores ADD COLUMN close_date DATE '\n"
        "               'CONSTRAINT dim_stores_close_after_open CHECK (close_date > open_date)')\n"
    )
    (tmp_path / "0002_chain.py").write_text(body, encoding="utf-8")
    monkeypatch.setattr(contract, "MIGRATIONS", tmp_path)
    table = contract.etl_tables()["grocery.dim_stores"]
    assert [(c.name, c.type) for c in table.columns] == [
        ("store_id", "integer"), ("street", "text"), ("open_date", "date"),
        ("close_date", "date"),
    ]


def test_a_uuid_column_is_understood(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The ETL's revision 0007 keys each dbt build on dbt's invocation id.
    migrations(tmp_path, monkeypatch,
               "CREATE TABLE ops.dbt_builds ("
               "build_id BIGSERIAL PRIMARY KEY, "
               "invocation_id UUID NOT NULL CONSTRAINT dbt_builds_invocation_id_key UNIQUE, "
               "load_id BIGINT REFERENCES ops.pipeline_runs (run_id))")
    table = contract.etl_tables()["ops.dbt_builds"]
    assert [(c.name, c.type, c.nullable) for c in table.columns] == [
        ("build_id", "bigint", False), ("invocation_id", "uuid", False),
        ("load_id", "bigint", True),
    ]
