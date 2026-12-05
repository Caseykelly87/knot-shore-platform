-- Grants for ks_reader, the stack's stand-in for the API's read-only
-- role: the same statements docs/runbook.md (first-time setup, step 3)
-- and the API's docs/deploy.md give for production, run as the owner
-- once the ETL's migrations have created the schemas. The default
-- privileges make tables a later migration adds readable too.
--
-- The marts schema is created here, empty, so that default privileges can
-- be set on it before dbt has built anything: every table dbt creates in
-- it, a mart that a later release adds included, is readable by ks_reader
-- from the moment it exists. dbt also grants KS_READ_ROLE (ks_reader) the
-- schema and each mart on every build; this makes that hold for a table
-- the build has not reached yet. The marts are not granted to
-- ks_landing_reader on purpose (see docker/postgres-init/01-read-role.sql).
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA grocery, ops, raw, public_analytics TO ks_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops, raw, public_analytics TO ks_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE knotshore IN SCHEMA grocery, ops, raw, public_analytics
  GRANT SELECT ON TABLES TO ks_reader;

CREATE SCHEMA IF NOT EXISTS marts;
GRANT USAGE ON SCHEMA marts TO ks_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE knotshore IN SCHEMA marts
  GRANT SELECT ON TABLES TO ks_reader;

GRANT USAGE ON SCHEMA grocery, ops, raw, public_analytics TO ks_landing_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops, raw, public_analytics TO ks_landing_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE knotshore IN SCHEMA grocery, ops, raw, public_analytics
  GRANT SELECT ON TABLES TO ks_landing_reader;
