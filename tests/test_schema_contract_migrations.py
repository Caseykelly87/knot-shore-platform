"""The migrations are read statement by statement. A column added later
with ALTER TABLE ... ADD COLUMN belongs to its table, after the columns
before it; any other ALTER, DROP or RENAME still fails the check, so a
migration that changes a column cannot slip past it."""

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
    "ALTER TABLE ops.pipeline_runs RENAME COLUMN detail TO note",
    "ALTER TABLE ops.pipeline_runs ALTER COLUMN detail SET NOT NULL",
    "ALTER TABLE ops.pipeline_runs ADD COLUMN a TEXT, ADD COLUMN b TEXT",
])
def test_any_other_change_is_not_understood(
    sql: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, sql)
    with pytest.raises(ValueError, match="not understood"):
        contract.etl_tables()
