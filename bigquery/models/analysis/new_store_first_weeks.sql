-- Average daily sales for each store that opened inside the data, by week
-- since opening, next to the comparable stores' average daily sales over
-- the same days. A ratio near 1 from week 0 means the store sold like an
-- established store from its first day. The simulator opens stores at
-- full volume with no ramp-up, so a flat ratio is expected here.
with first_date as (
    select min(date) as data_start from {{ ref('comp_store_day') }}
),

new_stores as (
    select s.store_id, s.open_date
    from {{ source('ks_marts', 'dim_store') }} as s
    cross join first_date as f
    where s.open_date >= f.data_start
),

comparable_days as (
    select date, avg(sales) as comparable_avg_sales
    from {{ ref('comp_store_day') }}
    where is_comparable
    group by date
),

new_store_days as (
    select
        d.store_id,
        n.open_date,
        d.date,
        d.sales,
        cast(floor({{ dbt.datediff('n.open_date', 'd.date', 'day') }} / 7) as {{ dbt.type_int() }})
            as weeks_since_open
    from {{ ref('comp_store_day') }} as d
    inner join new_stores as n
        on n.store_id = d.store_id
)

select
    n.store_id,
    n.open_date,
    n.weeks_since_open,
    count(*) as days_in_data,
    avg(n.sales) as avg_daily_sales,
    avg(c.comparable_avg_sales) as comparable_avg_daily_sales,
    avg(n.sales) / nullif(avg(c.comparable_avg_sales), 0) as ratio_to_comparable
from new_store_days as n
left join comparable_days as c
    on c.date = n.date
group by n.store_id, n.open_date, n.weeks_since_open
