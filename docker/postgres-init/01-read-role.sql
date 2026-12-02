-- Local stack only: a role standing in for the API's read-only role, so
-- the warehouse build's grants (KS_READ_ROLE) run against a real role and
-- scripts/acceptance.sh can read the marts as it. NOLOGIN: nothing
-- connects as it.
CREATE ROLE ks_reader NOLOGIN;
