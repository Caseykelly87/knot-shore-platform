-- Which stores count toward same-store sales in each fiscal period.
--
-- A store is comparable for a whole fiscal period when it opened at least
-- 364 days before the period starts and has no close date. 364 days is 52
-- weeks, the lag marts.yoy_comp uses, so a day is compared with the same
-- weekday a year earlier. Deciding per period, not per day, keeps a
-- store from joining the comparable set halfway through a period.
with periods as (
    select distinct fiscal_year, fiscal_period, period_start, period_end
    from {{ ref('stg_fiscal_day') }}
)

select
    p.fiscal_year,
    p.fiscal_period,
    p.period_start,
    p.period_end,
    s.store_id,
    s.open_date,
    s.close_date,
    coalesce(
        s.open_date <= {{ date_minus('p.period_start', 364, 'day') }}
        and s.close_date is null,
        false
    ) as is_comparable
from periods as p
cross join {{ source('ks_marts', 'dim_store') }} as s
