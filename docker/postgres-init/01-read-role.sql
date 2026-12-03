-- Local stack only: ks_reader stands in for the API's read-only role.
-- The api service connects as it, so the acceptance run proves the API
-- works with the grants production gives that role and no more. Its
-- password exists only on the compose network (see compose.yml).
--
-- This runs on the first start of an empty volume, before the ETL's
-- migrations create any schema, so the grants on the landing tables, the
-- run log and the macro tables are made later by the read-role-grants
-- service (docker/read-role-grants.sql). dbt grants the marts on every
-- build through KS_READ_ROLE. The statement timeout matches the one the
-- API's deploy guide sets on the production role.
CREATE ROLE ks_reader LOGIN PASSWORD 'local-only-reader-password';
ALTER ROLE ks_reader SET statement_timeout = '5s';
