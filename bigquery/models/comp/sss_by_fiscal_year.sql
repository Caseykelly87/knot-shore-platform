-- Same-store sales growth for each fiscal year. Comparability is still
-- decided per fiscal period, so a store that becomes comparable mid-year
-- counts from the first period it qualifies for.
with totals as (
    select
        fiscal_year,
        min(date) as first_date,
        max(date) as last_date,
        count(distinct date) as days_in_data,
        {{ same_store_columns() }}
    from {{ ref('comp_store_day') }}
    group by fiscal_year
)

select
    *,
    {{ growth_columns() }}
from totals
