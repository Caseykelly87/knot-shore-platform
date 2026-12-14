-- One row per calendar date in marts.dim_fiscal_date (the dates the data
-- covers), with the first and last date of its fiscal period and year.
select
    calendar_date as date,
    fiscal_year,
    fiscal_quarter,
    fiscal_period,
    fiscal_week,
    min(calendar_date) over (partition by fiscal_year, fiscal_period) as period_start,
    max(calendar_date) over (partition by fiscal_year, fiscal_period) as period_end,
    min(calendar_date) over (partition by fiscal_year) as year_start
from {{ source('ks_marts', 'dim_fiscal_date') }}
