{#- The columns every same-store sales rollup shares, from comp_store_day
    or comp_department_day rows. Comparable sales count only days that have
    a prior-year day for the same store, so both years cover the same
    store-days; a missing prior-year day drops out of both. -#}
{% macro same_store_columns() -%}
    count(distinct case when is_comparable then store_id end) as comparable_stores,
    count(distinct store_id) as stores_with_sales,
    sum(case when is_comparable and prior_year_sales is not null then sales end)
        as comp_sales,
    sum(case when is_comparable and prior_year_sales is not null then prior_year_sales end)
        as prior_comp_sales,
    sum(sales) as total_sales,
    sum(prior_year_sales) as prior_total_sales
{%- endmacro %}

{#- Percentages from the columns above, as fractions (0.031 is 3.1%).
    non_comp_contribution is what is left of all-store growth after the
    comparable stores' part: mostly stores that opened within the year. -#}
{% macro growth_columns() -%}
    comp_sales / nullif(prior_comp_sales, 0) - 1 as same_store_growth,
    total_sales / nullif(prior_total_sales, 0) - 1 as total_growth,
    (comp_sales - prior_comp_sales) / nullif(prior_total_sales, 0)
        as comp_contribution,
    total_sales / nullif(prior_total_sales, 0) - 1
        - (comp_sales - prior_comp_sales) / nullif(prior_total_sales, 0)
        as non_comp_contribution
{%- endmacro %}
