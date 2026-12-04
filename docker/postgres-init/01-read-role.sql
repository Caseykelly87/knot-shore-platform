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

-- ks_landing_reader exists only so the stack can ask the API the same
-- question over both of its read paths. It gets the grants ks_reader has
-- on the landing tables, the run log and the macro tables, and none on the
-- marts schema (no grant here, and dbt grants the marts only to
-- KS_READ_ROLE, which is ks_reader), so an API connected as it falls back
-- to the landing tables for every summary. scripts/check_mart_matches_
-- landing.py compares the two. Its timeout is longer than the production
-- role's because the landing path is the slower one and the point of the
-- comparison is the figures, not the speed.
CREATE ROLE ks_landing_reader LOGIN PASSWORD 'local-only-landing-password';
ALTER ROLE ks_landing_reader SET statement_timeout = '30s';
