-- One row per store, department and day, with the store's comparability
-- for that fiscal period and the same department's sales 364 days
-- earlier in the same store.
with department_day as (
    select
        date,
        store_id,
        department_id,
        cast(net_sales as {{ dbt.type_float() }}) as sales
    from {{ source('ks_marts', 'department_day') }}
)

select
    d.date,
    d.store_id,
    d.department_id,
    f.fiscal_year,
    f.fiscal_period,
    c.is_comparable,
    d.sales,
    p.sales as prior_year_sales
from department_day as d
inner join {{ ref('stg_fiscal_day') }} as f
    on f.date = d.date
inner join {{ ref('stg_store_comparability') }} as c
    on c.store_id = d.store_id
    and c.fiscal_year = f.fiscal_year
    and c.fiscal_period = f.fiscal_period
left join department_day as p
    on p.store_id = d.store_id
    and p.department_id = d.department_id
    and p.date = {{ date_minus('d.date', 364, 'day') }}
