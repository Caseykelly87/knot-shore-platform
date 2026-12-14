-- A comparable store opened at least 364 days before its period started.
select *
from {{ ref('stg_store_comparability') }}
where is_comparable
  and (open_date is null or open_date > {{ date_minus('period_start', 364, 'day') }})
