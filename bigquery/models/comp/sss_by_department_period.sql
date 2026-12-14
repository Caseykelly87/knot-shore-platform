-- Same-store sales growth for each department and fiscal period, from the
-- comparable stores only.
with totals as (
    select
        fiscal_year,
        fiscal_period,
        department_id,
        {{ same_store_columns() }}
    from {{ ref('comp_department_day') }}
    group by fiscal_year, fiscal_period, department_id
)

select
    *,
    {{ growth_columns() }}
from totals
