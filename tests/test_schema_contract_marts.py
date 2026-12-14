"""The marts the API reads are compared with the dbt contracts that the
ETL enforces on them: the names, the types, and that the contract is
enforced at all. Pure functions on text, no submodules needed."""

from __future__ import annotations

import ast

import check_schema_contract as contract

YAML = """\
version: 2

models:
  - name: store_day
    description: One row per store-day.
    config:
      contract:
        enforced: true
    columns:
      - name: date
        data_type: date
        description: The day.
      - name: total_sales
        data_type: numeric(14, 2)
        constraints: [{type: not_null}]
      - name: has_full_trailing_window
        data_type: boolean

  - name: loose_mart
    config:
      materialized: table
    columns:
      - name: store_id
        data_type: integer
"""


def api_table(name: str, **columns: str) -> contract.Table:
    return contract.Table(
        name,
        [contract.Column(column, kind, nullable=True) for column, kind in columns.items()],
        source="grocery.py",
    )


def test_parse_reads_models_columns_types_and_enforcement() -> None:
    marts = contract.parse_mart_contracts(YAML)
    assert set(marts) == {"store_day", "loose_mart"}
    assert marts["store_day"].enforced is True
    assert marts["store_day"].columns == {
        "date": "date",
        "total_sales": "numeric(14, 2)",
        "has_full_trailing_window": "boolean",
    }
    assert marts["loose_mart"].enforced is False
    assert marts["loose_mart"].columns == {"store_id": "integer"}


def test_a_matching_mart_has_no_problems() -> None:
    api = api_table("marts.store_day", date="date", total_sales="numeric(14, 2)")
    assert contract.compare_mart(api, contract.parse_mart_contracts(YAML)) == []


def test_a_type_that_differs_from_the_contract_is_a_problem() -> None:
    api = api_table("marts.store_day", total_sales="double precision")
    problems = contract.compare_mart(api, contract.parse_mart_contracts(YAML))
    assert len(problems) == 1
    assert "total_sales" in problems[0]
    assert "double precision" in problems[0] and "numeric(14, 2)" in problems[0]


def test_a_column_the_contract_does_not_have_is_a_problem() -> None:
    api = api_table("marts.store_day", store_id="integer")
    problems = contract.compare_mart(api, contract.parse_mart_contracts(YAML))
    assert len(problems) == 1 and "store_id" in problems[0]


def test_a_mart_without_an_enforced_contract_is_a_problem() -> None:
    api = api_table("marts.loose_mart", store_id="integer")
    problems = contract.compare_mart(api, contract.parse_mart_contracts(YAML))
    assert len(problems) == 1 and "contract" in problems[0]


def test_a_mart_with_no_model_is_a_problem() -> None:
    api = api_table("marts.missing", store_id="integer")
    problems = contract.compare_mart(api, contract.parse_mart_contracts(YAML))
    assert len(problems) == 1 and "missing" in problems[0]


def not_null(table: contract.Table, *names: str) -> contract.Table:
    for column in table.columns:
        if column.name in names:
            column.nullable = False
    return table


def test_a_not_null_api_column_on_a_nullable_contract_column_is_a_problem() -> None:
    """The API would promise a value the mart is allowed to leave null."""
    api = not_null(api_table("marts.store_day", has_full_trailing_window="boolean"),
                   "has_full_trailing_window")
    problems = contract.compare_mart(api, contract.parse_mart_contracts(YAML))
    assert problems == [
        "marts.store_day.has_full_trailing_window: API declares NOT NULL, "
        "the dbt contract allows NULL"
    ]


def test_a_not_null_api_column_on_a_not_null_contract_column_matches() -> None:
    api = not_null(api_table("marts.store_day", total_sales="numeric(14, 2)"), "total_sales")
    assert contract.compare_mart(api, contract.parse_mart_contracts(YAML)) == []


KEYED = """models:
  - name: store_day
    config:
      contract:
        enforced: true
    constraints:
      - type: primary_key
        columns: [date, store_id]
    columns:
      - name: date
        data_type: date
      - name: store_id
        data_type: integer
      - name: region
        data_type: text
        constraints:
          - type: not_null
      - name: note
        data_type: text
        data_tests: [not_null]
"""


def test_primary_key_and_block_not_null_constraints_count_as_not_null() -> None:
    """A primary key column is NOT NULL in Postgres, and a not_null
    constraint can be written as a block. A not_null data test is checked
    after the build, not enforced on the table, so it does not count."""
    marts = contract.parse_mart_contracts(KEYED)
    assert marts["store_day"].not_null == {"date", "store_id", "region"}
    api = not_null(api_table("marts.store_day", date="date", store_id="integer",
                             region="text", note="text"),
                   "date", "store_id", "region", "note")
    assert contract.compare_mart(api, marts) == [
        "marts.store_day.note: API declares NOT NULL, the dbt contract allows NULL"
    ]


def test_the_api_types_numeric_and_boolean_as_the_contract_spells_them() -> None:
    def kind(source: str) -> str:
        return contract._api_type(ast.parse(source, mode="eval").body)

    assert kind("Numeric(14, 2)") == "numeric(14, 2)"
    assert kind("Numeric(9, 4)") == "numeric(9, 4)"
    assert kind("Boolean") == "boolean"
    assert kind("Double") == "double precision"


MACRO_BUILT = """\
models:
  - name: store_summary
    description: >
      Built from a macro, so its SQL file has no column list to read.
    config:
      contract:
        enforced: true
    data_tests:
      - unique_combination:
          arguments:
            columns: [section, store_id]
    columns:
      - name: section
        data_type: text
        constraints: [{type: not_null}]
        data_tests:
          - accepted_values:
              arguments:
                values: [store, day]
      - name: year_total_sales
        data_type: double precision
"""


def test_a_macro_built_model_is_read_from_its_contract_alone() -> None:
    marts = contract.parse_mart_contracts(MACRO_BUILT)
    assert marts["store_summary"].enforced is True
    assert marts["store_summary"].columns == {
        "section": "text", "year_total_sales": "double precision",
    }
    api = api_table("marts.store_summary", section="text", year_total_sales="double precision")
    assert contract.compare_mart(api, marts) == []


def test_numeric_without_precision_is_refused_not_guessed() -> None:
    import pytest

    with pytest.raises(ValueError, match="precision"):
        contract._api_type(ast.parse("Numeric", mode="eval").body)


MACROS = """\
{% macro mart_builds_relation() -%}
    marts.mart_builds
{%- endmacro %}


{% macro create_mart_builds() -%}
    create schema if not exists marts;
    create table if not exists {{ mart_builds_relation() }} (
        mart_name text primary key,
        source_load_id bigint,
        built_at timestamptz not null
    )
{%- endmacro %}
"""


def test_a_table_a_dbt_macro_creates_is_read_from_its_create_statement() -> None:
    tables = contract.parse_macro_tables(MACROS, "incremental_dates.sql")
    builds = tables["marts.mart_builds"]
    assert [(c.name, c.type, c.nullable) for c in builds.columns] == [
        ("mart_name", "text", False),
        ("source_load_id", "bigint", True),
        ("built_at", "timestamptz", False),
    ]


def test_the_api_read_of_a_macro_table_is_compared_with_its_columns() -> None:
    tables = contract.parse_macro_tables(MACROS, "incremental_dates.sql")
    api = contract.Table("marts.mart_builds", [
        contract.Column("mart_name", "text", nullable=False),
        contract.Column("source_load_id", "bigint", nullable=True),
        contract.Column("built_at", "timestamptz", nullable=False),
    ], source="grocery.py")
    assert contract.compare(api, {}, {}, tables) == []
    wrong = contract.Table("marts.mart_builds", [
        contract.Column("built_at", "date", nullable=False),
    ], source="grocery.py")
    assert contract.compare(wrong, {}, {}, tables) == [
        "marts.mart_builds.built_at: API reads date, incremental_dates.sql creates timestamptz",
    ]


def test_a_macro_table_whose_relation_macro_is_missing_is_not_guessed() -> None:
    import pytest

    text = "create table if not exists {{ nowhere() }} (a text)"
    with pytest.raises(ValueError, match="nowhere"):
        contract.parse_macro_tables(text, "x.sql")
