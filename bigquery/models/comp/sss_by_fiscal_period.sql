-- Same-store sales growth for each fiscal period, against the same 364-day
-- earlier days. FY2024 has no prior year in the data, so its growth
-- columns are null. The latest period may be part-way through; days_in_data
-- says how many of its days are in.
with totals as (
    select
        fiscal_year,
        fiscal_period,
        min(period_start) as period_start,
        max(date) as last_date,
        count(distinct date) as days_in_data,
        {{ same_store_columns() }}
    from {{ ref('comp_store_day') }}
    group by fiscal_year, fiscal_period
)

select
    *,
    {{ growth_columns() }}
from totals
