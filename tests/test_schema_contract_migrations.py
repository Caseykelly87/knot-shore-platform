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


TRIAGE = r'''
from alembic import op

USER_ID = r"^[A-Za-z0-9_]{1,64}$"

STATEMENTS: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS triage",
    "REVOKE ALL ON SCHEMA triage FROM PUBLIC",
    f"""
    CREATE TABLE triage.members (
        workspace_id UUID NOT NULL,
        user_id TEXT NOT NULL CONSTRAINT members_user_id_check CHECK (user_id ~ '{USER_ID}'),
        added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, user_id)
    )
    """,
    """
    CREATE TABLE triage.audit_log (
        audit_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        new_value JSONB
    )
    """,
    "INSERT INTO triage.members (workspace_id, user_id) VALUES (gen_random_uuid(), 'a')",
    """
    CREATE FUNCTION triage.current_user_id() RETURNS TEXT
        LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.user_id', true), '') $$
    """,
    """
    CREATE TRIGGER members_audit
        AFTER INSERT ON triage.members
        FOR EACH ROW EXECUTE FUNCTION triage.current_user_id()
    """,
    "ALTER TABLE triage.members ENABLE ROW LEVEL SECURITY",
    """
    CREATE POLICY members_read ON triage.members FOR SELECT
        USING (user_id = triage.current_user_id())
    """,
)

FUNCTIONS: tuple[str, ...] = ("triage.current_user_id()",)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)
    for function in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA triage TO ks_app")
    op.execute("SELECT 1")
'''


def test_the_triage_migration_reads_its_tables_and_passes_over_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revision 0008 keeps its statements in a tuple, some of them f-strings
    over a module-level pattern, and adds functions, triggers, policies,
    grants and row-level security, none of which changes a column."""
    (tmp_path / "0008_triage.py").write_text(TRIAGE, encoding="utf-8")
    monkeypatch.setattr(contract, "MIGRATIONS", tmp_path)
    statements = contract._executed_sql(tmp_path / "0008_triage.py")
    assert "user_id ~ '^[A-Za-z0-9_]{1,64}$'" in statements[2]
    assert "REVOKE ALL ON FUNCTION triage.current_user_id() FROM PUBLIC" in statements
    tables = contract.etl_tables()
    assert [(c.name, c.type, c.nullable) for c in tables["triage.members"].columns] == [
        ("workspace_id", "uuid", False), ("user_id", "text", False),
        ("added_at", "timestamptz", False),
    ]
    assert [(c.name, c.type) for c in tables["triage.audit_log"].columns] == [
        ("audit_id", "bigint"), ("new_value", "jsonb"),
    ]


@pytest.mark.parametrize("sql", [
    "ALTER TABLE ops.pipeline_runs DISABLE ROW LEVEL SECURITY",
    "ALTER TABLE ops.pipeline_runs ENABLE ROW LEVEL SECURITY, DROP COLUMN detail",
    "DROP POLICY runs_read ON ops.pipeline_runs",
])
def test_row_level_security_is_passed_over_only_when_it_is_switched_on(
    sql: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrations(tmp_path, monkeypatch, sql)
    with pytest.raises(ValueError, match="not understood"):
        contract.etl_tables()


def test_a_tuple_with_an_item_the_check_cannot_read_fails_its_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        "from alembic import op\n\nimport os\n\n"
        "STATEMENTS = ('SELECT 1', os.environ['SQL'])\n\n"
        "def upgrade() -> None:\n    for statement in STATEMENTS:\n"
        "        op.execute(statement)\n"
    )
    (tmp_path / "0002_later.py").write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match="not a literal this check can unroll"):
        contract._executed_sql(tmp_path / "0002_later.py")
