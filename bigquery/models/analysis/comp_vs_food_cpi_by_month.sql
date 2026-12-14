-- Same-store sales growth by calendar month next to the year-over-year
-- change in the consumer price index for food at home (BLS series
-- CUUR0000SAF11, not seasonally adjusted). Same-store growth above the
-- CPI change means comparable stores grew faster than food prices did.
-- The CPI change is null where either month's value is missing.
-- comp_days counts the days with comparable sales: December 2024 has
-- only two (December 30 and 31, the first days of FY2025), compared
-- with January 1 and 2, 2024, so its growth says little.
with comp_months as (
    select
        {{ month_of('date') }} as month,
        count(distinct date) as days_in_data,
        count(distinct case when is_comparable and prior_year_sales is not null then date end)
            as comp_days,
        sum(case when is_comparable and prior_year_sales is not null then sales end)
            as comp_sales,
        sum(case when is_comparable and prior_year_sales is not null then prior_year_sales end)
            as prior_comp_sales
    from {{ ref('comp_store_day') }}
    group by 1
),

food_cpi as (
    select
        cast(date as date) as month,
        value
    from {{ source('ks_landing', 'fact_economic_observations') }}
    where series_id = 'CUUR0000SAF11'
)

select
    c.month,
    c.days_in_data,
    c.comp_days,
    c.comp_sales,
    c.prior_comp_sales,
    c.comp_sales / nullif(c.prior_comp_sales, 0) - 1 as same_store_growth,
    cpi.value as food_at_home_cpi,
    prior_cpi.value as prior_year_food_at_home_cpi,
    cpi.value / nullif(prior_cpi.value, 0) - 1 as food_at_home_cpi_change,
    c.comp_sales / nullif(c.prior_comp_sales, 0) - cpi.value / nullif(prior_cpi.value, 0)
        as growth_above_food_cpi
from comp_months as c
left join food_cpi as cpi
    on cpi.month = c.month
left join food_cpi as prior_cpi
    on prior_cpi.month = {{ date_minus('c.month', 12, 'month') }}
