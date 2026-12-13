select date, store_id
from {{ ref('comp_store_day') }}
group by date, store_id
having count(*) > 1
