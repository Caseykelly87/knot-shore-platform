select fiscal_year, fiscal_period
from {{ ref('sss_by_fiscal_period') }}
group by fiscal_year, fiscal_period
having count(*) > 1
