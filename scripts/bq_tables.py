"""The tables the nightly BigQuery export copies, and their columns.

One entry per Postgres table: where it goes in BigQuery, how it is
partitioned and clustered, and every column with its Postgres type. The
export (scripts/export_bigquery.py) checks these columns against the
database before it reads a table, so a column the ETL adds, drops or
retypes stops that table's export with a message naming the column
instead of loading a table with another shape. The BigQuery types follow
from the Postgres types (BQ_TYPES), so the two cannot disagree.

Standard library only, so the scripts' unit tests can import it without
the export's packages. Decision 0018 says why each choice was made.
"""

from __future__ import annotations

from dataclasses import dataclass

# Postgres type, as information_schema.columns spells it (numeric with
# its precision and scale), to the BigQuery type it is loaded as.
# numeric becomes NUMERIC, which keeps 9 decimal places; the largest
# scale in these tables is 6, so no value is rounded.
BQ_TYPES = {
    "integer": "INT64",
    "bigint": "INT64",
    "double precision": "FLOAT64",
    "text": "STRING",
    "date": "DATE",
    "boolean": "BOOL",
}
NUMERIC_MAX_SCALE = 9


@dataclass(frozen=True)
class Column:
    name: str
    pg_type: str
    nullable: bool = True

    @property
    def bq_type(self) -> str:
        if self.pg_type.startswith("numeric("):
            scale = int(self.pg_type.rstrip(")").split(",")[1])
            if scale > NUMERIC_MAX_SCALE:
                raise ValueError(f"{self.name}: {self.pg_type} has more than "
                                 f"{NUMERIC_MAX_SCALE} decimal places")
            return "NUMERIC"
        return BQ_TYPES[self.pg_type]


@dataclass(frozen=True)
class Table:
    source: str
    dataset: str
    columns: tuple[Column, ...]
    # A daily table: month partitions on this date column, so a night
    # rewrites only the months that changed (load_id says which).
    partition_column: str | None = None
    clustering: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.source.split(".", 1)[1]

    @property
    def schema(self) -> str:
        return self.source.split(".", 1)[0]

    @property
    def destination(self) -> str:
        return f"{self.dataset}.{self.name}"

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)


DATASETS = ("ks_landing", "ks_marts", "ks_analytics", "ks_meta")

TABLES: tuple[Table, ...] = (
    Table(
        "grocery.department_daily_metrics", "ks_landing",
        partition_column="date", clustering=('store_id', 'department_id'),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("department_id", "integer", nullable=False),
            Column("net_sales", "double precision", nullable=False),
            Column("transactions", "integer", nullable=False),
            Column("units_sold", "integer", nullable=False),
            Column("gross_margin_pct", "double precision", nullable=False),
            Column("load_id", "bigint", nullable=False),
            Column("line_no", "integer", nullable=False),
        ),
    ),
    Table(
        "grocery.store_daily_metrics", "ks_landing",
        partition_column="date", clustering=('store_id',),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("total_sales", "double precision", nullable=False),
            Column("transaction_count", "integer", nullable=False),
            Column("avg_basket_size", "double precision"),
            Column("labor_cost_pct", "double precision"),
            Column("load_id", "bigint", nullable=False),
            Column("line_no", "integer", nullable=False),
        ),
    ),
    Table(
        "grocery.anomaly_flags", "ks_landing",
        partition_column="date", clustering=('store_id',),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("rule_id", "text", nullable=False),
            Column("actual_value", "double precision", nullable=False),
            Column("expected_low", "double precision", nullable=False),
            Column("expected_high", "double precision", nullable=False),
            Column("distance_from_band", "double precision", nullable=False),
            Column("severity_score", "double precision", nullable=False),
            Column("severity_level", "text", nullable=False),
            Column("load_id", "bigint", nullable=False),
            Column("line_no", "integer", nullable=False),
        ),
    ),
    Table(
        "grocery.dim_stores", "ks_landing",
        columns=(
            Column("store_id", "integer", nullable=False),
            Column("store_name", "text"),
            Column("street", "text"),
            Column("city", "text"),
            Column("zip", "text"),
            Column("county_fips", "text"),
            Column("trade_area_profile", "text"),
            Column("sqft", "integer"),
            Column("open_date", "date"),
            Column("base_daily_revenue", "double precision"),
            Column("subdivision", "text"),
            Column("close_date", "date"),
            Column("region", "text"),
        ),
    ),
    Table(
        "grocery.promotions", "ks_landing",
        columns=(
            Column("department_id", "integer", nullable=False),
            Column("start_date", "date", nullable=False),
            Column("end_date", "date", nullable=False),
            Column("load_id", "bigint", nullable=False),
        ),
    ),
    Table(
        "raw.fact_economic_observations", "ks_landing",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("date", "text", nullable=False),
            Column("value", "double precision"),
            Column("source", "text", nullable=False),
        ),
    ),
    Table(
        "raw.dim_series", "ks_landing",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("source", "text", nullable=False),
            Column("frequency", "text"),
        ),
    ),
    Table(
        "marts.department_day", "ks_marts",
        partition_column="date", clustering=('store_id', 'department_id'),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("department_id", "integer", nullable=False),
            Column("net_sales", "numeric(14, 2)", nullable=False),
            Column("transactions", "integer", nullable=False),
            Column("units_sold", "integer", nullable=False),
            Column("gross_margin_pct", "numeric(9, 4)", nullable=False),
            Column("gross_margin_dollars", "numeric(20, 6)", nullable=False),
            Column("source_row_count", "integer", nullable=False),
            Column("load_id", "bigint", nullable=False),
        ),
    ),
    Table(
        "marts.store_day", "ks_marts",
        partition_column="date", clustering=('store_id',),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("total_sales", "numeric(14, 2)", nullable=False),
            Column("transaction_count", "integer", nullable=False),
            Column("avg_basket_size", "double precision"),
            Column("labor_cost_pct", "numeric(9, 4)"),
            Column("trailing_28d_avg_sales", "numeric(14, 2)", nullable=False),
            Column("trailing_28d_days", "integer", nullable=False),
            Column("has_full_trailing_window", "boolean", nullable=False),
            Column("flag_count", "integer", nullable=False),
            Column("info_count", "integer", nullable=False),
            Column("warning_count", "integer", nullable=False),
            Column("critical_count", "integer", nullable=False),
            Column("load_id", "bigint", nullable=False),
        ),
    ),
    Table(
        "marts.exception_list", "ks_marts",
        partition_column="date", clustering=('store_id',),
        columns=(
            Column("date", "date", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("rule_id", "text", nullable=False),
            Column("actual_value", "double precision", nullable=False),
            Column("expected_low", "double precision", nullable=False),
            Column("expected_high", "double precision", nullable=False),
            Column("distance_from_band", "double precision", nullable=False),
            Column("severity_score", "double precision", nullable=False),
            Column("severity_level", "text", nullable=False),
            Column("load_id", "bigint", nullable=False),
        ),
    ),
    Table(
        "marts.store_summary", "ks_marts",
        columns=(
            Column("section", "text", nullable=False),
            Column("store_id", "integer", nullable=False),
            Column("store_name", "text"),
            Column("street", "text"),
            Column("subdivision", "text"),
            Column("city", "text"),
            Column("zip", "text"),
            Column("county_fips", "text"),
            Column("region", "text"),
            Column("trade_area_profile", "text"),
            Column("sqft", "integer"),
            Column("open_date", "date"),
            Column("close_date", "date"),
            Column("is_open", "boolean"),
            Column("base_daily_revenue", "double precision"),
            Column("window_start", "date"),
            Column("window_end", "date"),
            Column("total_sales", "double precision"),
            Column("total_transactions", "bigint"),
            Column("exception_count", "integer"),
            Column("info_count", "integer"),
            Column("warning_count", "integer"),
            Column("critical_count", "integer"),
            Column("current_year", "integer"),
            Column("prior_year", "integer"),
            Column("year_start", "date"),
            Column("year_end", "date"),
            Column("year_total_sales", "double precision"),
            Column("year_total_transactions", "bigint"),
            Column("year_avg_labor_cost_pct", "double precision"),
            Column("year_duplicate_rows_dropped", "integer"),
            Column("date", "date"),
            Column("prior_year_total_sales", "double precision"),
            Column("department_id", "integer"),
            Column("net_sales", "double precision"),
            Column("revenue_share", "double precision"),
            Column("rule_id", "text"),
            Column("actual_value", "double precision"),
            Column("expected_low", "double precision"),
            Column("expected_high", "double precision"),
            Column("distance_from_band", "double precision"),
            Column("severity_score", "double precision"),
            Column("severity_level", "text"),
            Column("source_load_id", "bigint"),
        ),
    ),
    Table(
        "marts.department_summary", "ks_marts",
        columns=(
            Column("period_grain", "text", nullable=False),
            Column("period", "text"),
            Column("period_start", "date"),
            Column("period_end", "date"),
            Column("department_id", "integer", nullable=False),
            Column("date", "date"),
            Column("store_id", "integer"),
            Column("store_name", "text"),
            Column("trade_area_profile", "text"),
            Column("sort_order", "integer"),
            Column("net_sales", "double precision", nullable=False),
            Column("transactions", "bigint"),
            Column("units_sold", "bigint"),
            Column("store_count", "integer"),
            Column("days_with_sales", "integer"),
            Column("gross_margin_dollars", "double precision"),
            Column("gross_margin_pct", "double precision"),
            Column("avg_daily_sales", "double precision"),
            Column("revenue_share", "double precision"),
            Column("exact_duplicate_rows_dropped", "integer"),
            Column("data_start", "date"),
            Column("data_end", "date"),
            Column("total_stores", "integer"),
            Column("source_load_id", "bigint"),
        ),
    ),
    Table(
        "marts.dashboard_summary", "ks_marts",
        columns=(
            Column("section", "text", nullable=False),
            Column("period", "text"),
            Column("period_start", "date"),
            Column("period_end", "date"),
            Column("date", "date"),
            Column("store_id", "integer"),
            Column("store_name", "text"),
            Column("trade_area_profile", "text"),
            Column("sort_order", "integer"),
            Column("store_count", "integer"),
            Column("total_sales", "double precision"),
            Column("total_transactions", "bigint"),
            Column("avg_labor_cost_pct", "double precision"),
            Column("avg_sales_per_store", "double precision"),
            Column("exception_count", "integer"),
            Column("info_count", "integer"),
            Column("warning_count", "integer"),
            Column("critical_count", "integer"),
            Column("store_days", "bigint"),
            Column("source_load_id", "bigint"),
        ),
    ),
    Table(
        "marts.fct_anomaly_summary", "ks_marts",
        columns=(
            Column("rule_id", "text"),
            Column("rule_group", "text"),
            Column("store_id", "integer"),
            Column("flag_month", "date"),
            Column("flag_count", "bigint"),
            Column("info_count", "bigint"),
            Column("warning_count", "bigint"),
            Column("critical_count", "bigint"),
            Column("max_severity_score", "double precision"),
        ),
    ),
    Table(
        "marts.fct_department_margin_by_fiscal_period", "ks_marts",
        columns=(
            Column("fiscal_year", "integer"),
            Column("fiscal_period", "integer"),
            Column("department_id", "integer"),
            Column("first_sales_date", "date"),
            Column("last_sales_date", "date"),
            Column("days_in_data", "integer"),
            Column("store_days", "integer"),
            Column("net_sales", "numeric(18, 2)"),
            Column("units_sold", "bigint"),
            Column("gross_margin", "numeric(18, 2)"),
            Column("gross_margin_pct", "double precision"),
        ),
    ),
    Table(
        "marts.dim_fiscal_date", "ks_marts",
        columns=(
            Column("calendar_date", "date"),
            Column("calendar_year", "integer"),
            Column("calendar_month", "integer"),
            Column("iso_day_of_week", "integer"),
            Column("fiscal_year", "integer"),
            Column("fiscal_week", "integer"),
            Column("fiscal_period", "integer"),
            Column("fiscal_quarter", "integer"),
        ),
    ),
    Table(
        "marts.dim_store", "ks_marts",
        columns=(
            Column("store_id", "integer"),
            Column("store_name", "text"),
            Column("street", "text"),
            Column("subdivision", "text"),
            Column("city", "text"),
            Column("zip_code", "text"),
            Column("county_fips", "text"),
            Column("region", "text"),
            Column("trade_area_profile", "text"),
            Column("square_feet", "integer"),
            Column("open_date", "date"),
            Column("close_date", "date"),
            Column("base_daily_revenue", "numeric(14, 2)"),
        ),
    ),
    Table(
        "public_analytics.mart_inflation", "ks_marts",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("observation_date", "date", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("value", "double precision"),
            Column("source", "text"),
        ),
    ),
    Table(
        "public_analytics.mart_labor_market", "ks_marts",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("observation_date", "date", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("value", "double precision"),
            Column("source", "text"),
        ),
    ),
    Table(
        "public_analytics.mart_gdp", "ks_marts",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("observation_date", "date", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("value", "double precision"),
            Column("source", "text"),
        ),
    ),
    Table(
        "public_analytics.mart_economic_summary", "ks_marts",
        columns=(
            Column("series_id", "text", nullable=False),
            Column("series_name", "text", nullable=False),
            Column("source", "text"),
            Column("latest_date", "date"),
            Column("latest_value", "double precision"),
        ),
    ),
)
