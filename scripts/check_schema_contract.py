#!/usr/bin/env python3
"""Check the API's read models against the ETL's schema at the pins.

The ETL owns the database through its Alembic migrations
(``services/etl/migrations/versions/*.py``) and builds the marts with dbt;
every mart has an enforced contract (``services/etl/warehouse/models/
marts/*.yml``) that fixes its columns and types. The API declares the
tables it reads in ``services/api/app/models/grocery.py`` (SQLAlchemy
Core) and ``services/api/app/models/economic.py`` (ORM classes). This
script reads all of them as text, so it needs no database and no
packages, and checks every table the API declares:

* the table exists in the migrations (or, for ``marts.*``, as a dbt model
  with an enforced contract, or as a table a warehouse macro creates with
  ``create table``, such as ``marts.mart_builds``);
* every column the API declares exists there with the same type (for a
  mart, the contract's ``data_type``, numeric precision included);
* a column the API declares NOT NULL is NOT NULL in the migrations (the
  reverse is harmless for reads and is allowed);
* the API's columns appear in the migration's column order.

The contracts are read with a small line parser, not a YAML library, so
the check stays standard library only; it relies on the files' two-space
indentation and fails on a mart it cannot find rather than skipping it.

A column added later with ``ALTER TABLE ... ADD COLUMN`` (one per
statement) is appended to its table; one renamed with ``ALTER TABLE ...
RENAME COLUMN`` keeps its place and type under the new name; an
``UPDATE`` changes rows, not columns, and is passed over. So are the
statements that change no table's columns: ``INSERT`` and ``SELECT``,
``GRANT`` and ``REVOKE``, ``CREATE FUNCTION``, ``CREATE TRIGGER`` and
``CREATE POLICY``, and ``ALTER TABLE ... ENABLE ROW LEVEL SECURITY``
(the ETL's revision 0008, the triage schema). A function's body is not
read: a function a migration only creates changes nothing until it is
called. Any other statement in an ``upgrade()`` that this script does
not understand (another ``ALTER TABLE``, ``DROP``, a table ``RENAME``)
fails the check instead of being skipped, so a later migration cannot
slip past it.

The statements may sit in a module-level tuple that ``upgrade()`` loops
over, written as strings or as f-strings that use module-level string
constants (revision 0008 writes its id patterns into its checks that
way).

Standard library only. Exits 0 when every declared table matches, 1
otherwise, listing each difference.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ETL = ROOT / "services" / "etl"
API = ROOT / "services" / "api"
MIGRATIONS = ETL / "migrations" / "versions"
MART_CONTRACTS = ETL / "warehouse" / "models" / "marts"
WAREHOUSE_MACROS = ETL / "warehouse" / "macros"
API_MODELS = (API / "app" / "models" / "grocery.py", API / "app" / "models" / "economic.py")

# Postgres spellings, normalised.
SQL_TYPES = {
    "BIGSERIAL": "bigint", "BIGINT": "bigint", "INTEGER": "integer", "INT": "integer",
    "TEXT": "text", "DATE": "date", "DOUBLE PRECISION": "double precision",
    "TIMESTAMPTZ": "timestamptz", "TIMESTAMP WITH TIME ZONE": "timestamptz",
    "UUID": "uuid", "JSONB": "jsonb",
}
# SQLAlchemy type names, as the Postgres dialect compiles them. String and
# Text read the same; Float without precision is double precision.
API_TYPES = {
    "BigInteger": "bigint", "Integer": "integer", "Text": "text", "String": "text",
    "Date": "date", "Double": "double precision", "Float": "double precision",
    "Boolean": "boolean",
}


@dataclass
class Column:
    name: str
    type: str | None
    nullable: bool


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)
    source: str = ""

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


# ---------------------------------------------------------------------------
# ETL migrations
# ---------------------------------------------------------------------------


def _string_constants(tree: ast.Module) -> dict[str, list[str]]:
    """Module-level ``NAME = ("a", "b")`` tuples, for ``for x in NAME`` loops.

    An item may be an f-string that uses a module-level string constant
    defined above it (``USER_ID = r"..."``, then ``f"... '{USER_ID}' ..."``);
    a tuple with any other item is left out, and a loop over it fails."""
    strings: dict[str, str] = {}
    found: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        target = node.targets[0] if isinstance(node, ast.Assign) else node.target
        if not isinstance(target, ast.Name):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            strings[target.id] = node.value.value
        elif isinstance(node.value, ast.Tuple):
            items = [_render(item, strings) for item in node.value.elts]
            if all(item is not None for item in items):
                found[target.id] = [item for item in items if item is not None]
    return found


def _render(node: ast.expr, names: dict[str, str]) -> str | None:
    """A string or f-string argument with loop variables substituted, or a
    loop variable itself."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            elif (
                isinstance(value, ast.FormattedValue)
                and isinstance(value.value, ast.Name)
                and value.value.id in names
            ):
                parts.append(names[value.value.id])
            else:
                return None
        return "".join(parts)
    return None


def _executed_sql(path: Path) -> list[str]:
    """Every SQL string ``upgrade()`` passes to ``op.execute``, loops unrolled."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = _string_constants(tree)
    upgrade = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None,
    )
    if upgrade is None:
        raise ValueError(f"{path.name}: no upgrade() function")
    statements: list[str] = []

    def visit(body: list[ast.stmt], names: dict[str, str]) -> None:
        for stmt in body:
            if isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name):
                if isinstance(stmt.iter, ast.Name) and stmt.iter.id in constants:
                    values = constants[stmt.iter.id]
                else:
                    try:
                        values = list(ast.literal_eval(stmt.iter))
                    except ValueError:
                        raise ValueError(f"{path.name}: loop over {ast.unparse(stmt.iter)} "
                                         "is not a literal this check can unroll") from None
                for value in values:
                    visit(stmt.body, {**names, stmt.target.id: value})
                continue
            for call in ast.walk(stmt):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "execute"
                ):
                    sql = _render(call.args[0], names) if call.args else None
                    if sql is None:
                        raise ValueError(
                            f"{path.name}: op.execute argument "
                            f"{ast.unparse(call.args[0])} is not a string this check can read"
                        )
                    statements.append(sql)
                elif (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "op"
                    and call.func.attr != "execute"
                ):
                    raise ValueError(
                        f"{path.name}: op.{call.func.attr}() is not understood by this check"
                    )

    visit(upgrade.body, {})
    return statements


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [" ".join(p.split()) for p in parts if p.strip()]


CREATE = re.compile(
    r"^\s*CREATE TABLE (?:IF NOT EXISTS )?([a-z_]+\.[a-z_]+)\s*\((.*)\)\s*$", re.S | re.I,
)
ADD_COLUMN = re.compile(
    r"^\s*ALTER TABLE ([a-z_]+\.[a-z_]+) ADD COLUMN (?:IF NOT EXISTS )?([a-z_]+) (.*)$",
    re.S | re.I,
)
RENAME_COLUMN = re.compile(
    r"^\s*ALTER TABLE ([a-z_]+\.[a-z_]+) RENAME COLUMN ([a-z_]+) TO ([a-z_]+)\s*$", re.I,
)
# Statements that change no table's columns.
ALLOWED = re.compile(
    r"^\s*(CREATE (SCHEMA|INDEX|UNIQUE INDEX|FUNCTION|TRIGGER|POLICY)|COMMENT ON|UPDATE"
    r"|INSERT INTO|SELECT|GRANT|REVOKE)\b"
    r"|^\s*ALTER TABLE [a-z_]+\.[a-z_]+ (ENABLE|FORCE) ROW LEVEL SECURITY\s*$",
    re.I,
)
TYPE_AT_START = re.compile(
    r"^(BIGSERIAL|BIGINT|INTEGER|INT|TEXT|DATE|DOUBLE PRECISION|TIMESTAMPTZ|"
    r"TIMESTAMP WITH TIME ZONE|UUID|JSONB)\b", re.I,
)


def _add_column(tables: dict[str, Table], source: str, name: str, col_name: str,
                rest: str) -> None:
    """``ALTER TABLE <name> ADD COLUMN <col_name> <rest>``: the column goes
    after the table's existing ones."""
    table = tables.get(name.lower())
    if table is None:
        raise ValueError(f"{source}: column added to {name}, which no earlier "
                         "migration creates: statement not understood by this check")
    kind = TYPE_AT_START.match(rest)
    if not kind:
        raise ValueError(f"{source}: {name}.{col_name}: type not understood: {rest[:40]}")
    table.columns.append(Column(
        col_name.lower(), SQL_TYPES[kind.group(1).upper()],
        nullable="NOT NULL" not in rest.upper(),
    ))


def _rename_column(tables: dict[str, Table], source: str, name: str, old: str,
                   new: str) -> None:
    """``ALTER TABLE <name> RENAME COLUMN <old> TO <new>``: the column keeps
    its place, type and nullability."""
    table = tables.get(name.lower())
    column = table.column(old.lower()) if table else None
    if column is None:
        raise ValueError(f"{source}: renames {name.lower()}.{old.lower()}, which no earlier "
                         "migration creates")
    column.name = new.lower()


def _parse_create(match: re.Match[str], source: str) -> Table:
    """A ``CREATE TABLE <name> (<body>)`` statement as a Table."""
    name, body = match.group(1).lower(), match.group(2)
    table = Table(name, source=source)
    primary: set[str] = set()
    for part in _split_top_level(body):
        upper = part.upper()
        key = re.match(r"PRIMARY KEY \(([^)]*)\)", part, re.I)
        if key:
            primary |= {c.strip().lower() for c in key.group(1).split(",")}
            continue
        if upper.startswith(("CONSTRAINT", "CHECK", "UNIQUE", "FOREIGN KEY")):
            continue
        col_name, _, rest = part.partition(" ")
        kind = TYPE_AT_START.match(rest)
        if not kind:
            raise ValueError(f"{source}: {name}.{col_name}: type not understood: {rest[:40]}")
        if "PRIMARY KEY" in rest.upper():
            primary.add(col_name.lower())
        table.columns.append(Column(
            col_name.lower(), SQL_TYPES[kind.group(1).upper()],
            nullable="NOT NULL" not in rest.upper(),
        ))
    for column in table.columns:
        if column.name in primary:
            column.nullable = False
    return table


def etl_tables() -> dict[str, Table]:
    tables: dict[str, Table] = {}
    files = sorted(MIGRATIONS.glob("*.py"))
    if not files:
        raise ValueError(f"no migrations in {MIGRATIONS}")
    for path in files:
        for sql in _executed_sql(path):
            added = ADD_COLUMN.match(" ".join(sql.split()))
            if added and not re.search(r",\s*ADD\b", added.group(3), re.I):
                _add_column(tables, path.name, *added.groups())
                continue
            renamed = RENAME_COLUMN.match(" ".join(sql.split()))
            if renamed:
                _rename_column(tables, path.name, *renamed.groups())
                continue
            match = CREATE.match(sql)
            if not match:
                if ALLOWED.match(sql):
                    continue
                first = " ".join(sql.split())[:80]
                raise ValueError(f"{path.name}: statement not understood by this check: {first}")
            table = _parse_create(match, path.name)
            tables[table.name] = table
    return tables


@dataclass
class MartContract:
    enforced: bool = False
    columns: dict[str, str] = field(default_factory=dict)
    # Columns the contract makes NOT NULL: a not_null or primary_key
    # constraint on the column, or a model primary_key that lists it.
    not_null: set[str] = field(default_factory=set)


_MODEL = re.compile(r"^  - name: (\w+)\s*$")
_COLUMNS = re.compile(r"^    columns:\s*$")
_COLUMN = re.compile(r"^      - name: (\w+)\s*$")
_DATA_TYPE = re.compile(r"^        data_type: (.+?)\s*$")
_ENFORCED = re.compile(r"^        enforced: (true|false)\s*$")
_MODEL_CONSTRAINTS = re.compile(r"^    constraints:\s*$")
_MODEL_CONSTRAINT_TYPE = re.compile(r"^      - type: (\w+)\s*$")
_MODEL_CONSTRAINT_COLUMNS = re.compile(r"^        columns: \[(.*)\]\s*$")
_COLUMN_CONSTRAINTS_INLINE = re.compile(r"^        constraints: \[(.*)\]\s*$")
_COLUMN_CONSTRAINTS = re.compile(r"^        constraints:\s*$")
_COLUMN_CONSTRAINT_TYPE = re.compile(r"^          - type: (\w+)\s*$")
_COLUMN_KEY = re.compile(r"^        \w")
# Constraint types that make a column NOT NULL in Postgres. A not_null
# data test is not one: dbt runs it after the build, the table allows NULL.
_NOT_NULL_TYPES = ("not_null", "primary_key")


def parse_mart_contracts(text: str) -> dict[str, MartContract]:
    """Models in a dbt schema file: whether the contract is enforced, each
    column's ``data_type``, lower-cased, and the columns its constraints
    make NOT NULL. Reads the layout the ETL's files use: a model at two
    spaces of indent, ``config: contract: enforced:`` and a block of
    model ``constraints:`` under it, ``columns:`` at four, each column at
    six with its ``data_type`` and ``constraints`` (a list on one line or
    a block of ``- type:`` items) at eight."""
    models: dict[str, MartContract] = {}
    model: MartContract | None = None
    column: str | None = None
    in_contract = False
    # "model" inside a model's constraints block, "column" inside a
    # column's; model_type is the type of the model constraint being read.
    block: str | None = None
    model_type: str | None = None
    for line in text.splitlines():
        if match := _MODEL.match(line):
            model = models.setdefault(match.group(1), MartContract())
            column, in_contract, block = None, False, None
        elif model is None:
            continue
        elif line.strip() == "contract:":
            in_contract = True
        elif in_contract and (match := _ENFORCED.match(line)):
            model.enforced = match.group(1) == "true"
            in_contract = False
        elif _MODEL_CONSTRAINTS.match(line):
            column, block, model_type = None, "model", None
        elif block == "model" and (match := _MODEL_CONSTRAINT_TYPE.match(line)):
            model_type = match.group(1)
        elif block == "model" and (match := _MODEL_CONSTRAINT_COLUMNS.match(line)):
            if model_type == "primary_key":
                model.not_null.update(c.strip() for c in match.group(1).split(",") if c.strip())
        elif _COLUMNS.match(line):
            column, block = None, None
        elif match := _COLUMN.match(line):
            column, block = match.group(1), None
        elif column and (match := _COLUMN_CONSTRAINTS_INLINE.match(line)):
            if any(kind in match.group(1) for kind in _NOT_NULL_TYPES):
                model.not_null.add(column)
            block = None
        elif column and _COLUMN_CONSTRAINTS.match(line):
            block = "column"
        elif column and block == "column" and (match := _COLUMN_CONSTRAINT_TYPE.match(line)):
            if match.group(1) in _NOT_NULL_TYPES:
                model.not_null.add(column)
        elif column and (match := _DATA_TYPE.match(line)):
            model.columns[column] = match.group(1).lower()
            block = None
        elif column and _COLUMN_KEY.match(line):
            block = None
    return models


def mart_contracts() -> dict[str, MartContract]:
    files = sorted(MART_CONTRACTS.glob("*.yml"))
    if not files:
        raise ValueError(f"no dbt schema files in {MART_CONTRACTS}")
    contracts: dict[str, MartContract] = {}
    for path in files:
        contracts.update(parse_mart_contracts(path.read_text(encoding="utf-8")))
    return contracts


# A warehouse macro that names a relation, ``{% macro x_relation() -%}
# schema.table {%- endmacro %}``, and a ``create table [if not exists]
# {{ x_relation() }} (...)`` statement in any macro.
_RELATION_MACRO = re.compile(
    r"\{%-?\s*macro\s+(\w+)\(\)\s*-?%\}\s*([a-z_]+\.[a-z_]+)\s*\{%-?\s*endmacro\s*-?%\}",
    re.I,
)
_MACRO_CREATE = re.compile(
    r"create table (?:if not exists )?\{\{\s*(\w+)\(\)\s*\}\}\s*\((.*?)\)\s*(?:\{%|$)",
    re.S | re.I,
)


def parse_macro_tables(text: str, source: str) -> dict[str, Table]:
    """Tables a dbt macro file creates with ``create table`` on a relation
    another macro in the same file names (the warehouse's
    ``marts.mart_builds``). The column list is read like a migration's."""
    relations = {m.group(1): m.group(2).lower() for m in _RELATION_MACRO.finditer(text)}
    tables: dict[str, Table] = {}
    for match in _MACRO_CREATE.finditer(text):
        macro, body = match.group(1), match.group(2)
        if macro not in relations:
            raise ValueError(f"{source}: create table on {{{{ {macro}() }}}}, a relation this "
                             "check cannot resolve")
        create = CREATE.match(f"CREATE TABLE {relations[macro]} ({body})")
        if create is None:
            raise ValueError(f"{source}: create table on {relations[macro]} not understood")
        table = _parse_create(create, source)
        tables[table.name] = table
    return tables


def macro_tables() -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for path in sorted(WAREHOUSE_MACROS.glob("*.sql")):
        tables.update(parse_macro_tables(path.read_text(encoding="utf-8"), path.name))
    return tables


# ---------------------------------------------------------------------------
# API read models
# ---------------------------------------------------------------------------


def _kwarg(call: ast.Call, name: str) -> object:
    for kw in call.keywords:
        if kw.arg == name:
            return ast.literal_eval(kw.value)
    return None


def _type_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    raise ValueError(f"type not understood: {ast.unparse(node)}")


def _api_type(type_node: ast.expr) -> str:
    name = _type_name(type_node)
    if name == "Numeric":
        if not (isinstance(type_node, ast.Call) and len(type_node.args) == 2):
            raise ValueError("Numeric needs a precision and a scale: Numeric(14, 2)")
        precision, scale = (ast.literal_eval(arg) for arg in type_node.args)
        return f"numeric({precision}, {scale})"
    if name == "DateTime":
        timezone = isinstance(type_node, ast.Call) and _kwarg(type_node, "timezone")
        return "timestamptz" if timezone else "timestamp"
    if name not in API_TYPES:
        raise ValueError(f"API type {name} has no mapping in this check")
    return API_TYPES[name]


def api_tables() -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for path in API_MODELS:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # SQLAlchemy Core: Table("name", metadata, Column(...), ..., schema="s")
            if isinstance(node, ast.Call) and _type_name(node.func) == "Table" and node.args:
                schema = _kwarg(node, "schema")
                name = f"{schema}.{ast.literal_eval(node.args[0])}"
                table = Table(name, source=path.name)
                for arg in node.args[2:]:
                    if isinstance(arg, ast.Call) and _type_name(arg.func) == "Column":
                        pk = bool(_kwarg(arg, "primary_key"))
                        nullable = _kwarg(arg, "nullable")
                        table.columns.append(Column(
                            ast.literal_eval(arg.args[0]), _api_type(arg.args[1]),
                            nullable=(not pk) if nullable is None else bool(nullable),
                        ))
                tables[name] = table
            # ORM: class X(Base): __tablename__, __table_args__, mapped_column(...)
            if isinstance(node, ast.ClassDef):
                tablename = schema = None
                columns: list[Column] = []
                for stmt in node.body:
                    if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
                        if stmt.targets[0].id == "__tablename__":
                            tablename = ast.literal_eval(stmt.value)
                        elif stmt.targets[0].id == "__table_args__":
                            schema = ast.literal_eval(stmt.value).get("schema")
                    if (
                        isinstance(stmt, ast.AnnAssign)
                        and isinstance(stmt.target, ast.Name)
                        and isinstance(stmt.value, ast.Call)
                        and _type_name(stmt.value.func) == "mapped_column"
                    ):
                        call = stmt.value
                        pk = bool(_kwarg(call, "primary_key"))
                        nullable = _kwarg(call, "nullable")
                        if nullable is None:
                            nullable = (not pk) and "None" in ast.unparse(stmt.annotation)
                        columns.append(Column(
                            stmt.target.id, _api_type(call.args[0]), bool(nullable),
                        ))
                if tablename:
                    tables[f"{schema or 'public'}.{tablename}"] = Table(
                        f"{schema or 'public'}.{tablename}", columns, path.name,
                    )
    if not tables:
        raise ValueError("no read models found in the API")
    return tables


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def compare_mart(api: Table, contracts: dict[str, MartContract]) -> list[str]:
    """The API's declared mart columns against the mart's dbt contract."""
    bare = api.name.partition(".")[2]
    mart = contracts.get(bare)
    if mart is None:
        return [f"{api.name} ({api.source}): no dbt model {bare} in the marts' schema files"]
    problems: list[str] = []
    if not mart.enforced:
        problems.append(f"{api.name}: the dbt model has no enforced contract")
    for column in api.columns:
        declared = mart.columns.get(column.name)
        if declared is None:
            problems.append(
                f"{api.name}.{column.name} ({api.source}): not a column of the dbt contract"
            )
        else:
            if declared != column.type:
                problems.append(
                    f"{api.name}.{column.name}: API reads {column.type}, "
                    f"the dbt contract says {declared}"
                )
            if not column.nullable and column.name not in mart.not_null:
                problems.append(
                    f"{api.name}.{column.name}: API declares NOT NULL, "
                    "the dbt contract allows NULL"
                )
    return problems


def compare(
    api: Table, etl: dict[str, Table], contracts: dict[str, MartContract] | None = None,
    macros: dict[str, Table] | None = None,
) -> list[str]:
    if api.name.partition(".")[0] == "marts":
        contracts = contracts if contracts is not None else mart_contracts()
        made = macros if macros is not None else macro_tables()
        if api.name.partition(".")[2] in contracts or api.name not in made:
            return compare_mart(api, contracts)
        etl = made
    problems: list[str] = []
    target = etl.get(api.name)
    if target is None:
        return [f"{api.name} ({api.source}): no CREATE TABLE in the ETL's migrations"]
    positions = []
    for column in api.columns:
        found = target.column(column.name)
        if found is None:
            problems.append(f"{api.name}.{column.name} ({api.source}): not in {target.source}")
            continue
        positions.append(target.columns.index(found))
        if found.type != column.type:
            problems.append(
                f"{api.name}.{column.name}: API reads {column.type}, "
                f"{target.source} creates {found.type}"
            )
        if not column.nullable and found.nullable:
            problems.append(
                f"{api.name}.{column.name}: API declares NOT NULL, {target.source} allows NULL"
            )
    if positions != sorted(positions):
        problems.append(f"{api.name}: API column order differs from {target.source}")
    return problems


def main() -> int:
    try:
        etl = etl_tables()
        api = api_tables()
        contracts = mart_contracts()
        macros = macro_tables()
    except OSError as exc:
        print(f"Schema check FAILED: {exc} (is every submodule checked out?)")
        return 1
    except (ValueError, SyntaxError) as exc:
        print(f"Schema check FAILED: {exc}")
        return 1
    failures: list[str] = []
    for name in sorted(api):
        problems = compare(api[name], etl, contracts, macros)
        if problems:
            failures += problems
        else:
            if name in macros and name.partition(".")[2] not in contracts:
                kind = f"dbt macro, {macros[name].source}"
            elif name.startswith("marts."):
                kind = "dbt contract"
            else:
                kind = etl[name].source
            print(f"ok     {name}: {len(api[name].columns)} columns match ({kind})")
    if failures:
        print("Schema check FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(f"The API's {len(api)} read models match the ETL's migrations, dbt contracts "
          "and warehouse macros.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
