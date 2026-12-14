-- Comparable sales are part of total sales, never more.
select *
from {{ ref('sss_by_fiscal_period') }}
where comp_sales > total_sales + 0.01
