{#- The date arithmetic the models need, written once per database: BigQuery
    in production, DuckDB in CI (tests/test_bigquery_models.py). -#}

{#- The date `n` days or months before `column`, as a DATE. -#}
{% macro date_minus(column, n, unit) -%}
  {{ return(adapter.dispatch('date_minus')(column, n, unit)) }}
{%- endmacro %}

{% macro bigquery__date_minus(column, n, unit) -%}
  date_sub({{ column }}, interval {{ n }} {{ unit }})
{%- endmacro %}

{% macro default__date_minus(column, n, unit) -%}
  cast({{ column }} - interval '{{ n }} {{ unit }}' as date)
{%- endmacro %}

{#- The first day of the month `column` falls in, as a DATE. -#}
{% macro month_of(column) -%}
  {{ return(adapter.dispatch('month_of')(column)) }}
{%- endmacro %}

{% macro bigquery__month_of(column) -%}
  date_trunc({{ column }}, month)
{%- endmacro %}

{% macro default__month_of(column) -%}
  cast(date_trunc('month', {{ column }}) as date)
{%- endmacro %}
