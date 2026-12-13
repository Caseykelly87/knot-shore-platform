-- One row per store and day with sales, its fiscal calendar, whether the
-- store is comparable in that fiscal period, and the same store's sales
-- 364 days earlier (null when that day is not in the data).
with store_day as (
    select
        date,
        store_id,
        cast(total_sales as {{ dbt.type_float() }}) as sales
    from {{ source('ks_marts', 'store_day') }}
)

select
    d.date,
    d.store_id,
    f.fiscal_year,
    f.fiscal_quarter,
    f.fiscal_period,
    f.fiscal_week,
    f.period_start,
    c.is_comparable,
    d.sales,
    {{ date_minus('d.date', 364, 'day') }} as prior_year_date,
    p.sales as prior_year_sales
from store_day as d
inner join {{ ref('stg_fiscal_day') }} as f
    on f.date = d.date
inner join {{ ref('stg_store_comparability') }} as c
    on c.store_id = d.store_id
    and c.fiscal_year = f.fiscal_year
    and c.fiscal_period = f.fiscal_period
left join store_day as p
    on p.store_id = d.store_id
    and p.date = {{ date_minus('d.date', 364, 'day') }}
