-- Grants for ks_reader, the stack's stand-in for the API's read-only
-- role: the same statements docs/runbook.md (first-time setup, step 3)
-- and the API's docs/deploy.md give for production, run as the owner
-- once the ETL's migrations have created the schemas. The default
-- privileges make tables a later migration adds readable too. The marts
-- are not granted here: dbt drops and recreates them on every build and
-- grants them itself through KS_READ_ROLE, as in production.
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA grocery, ops, raw, public_analytics TO ks_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA grocery, ops, raw, public_analytics TO ks_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE knotshore IN SCHEMA grocery, ops, raw, public_analytics
  GRANT SELECT ON TABLES TO ks_reader;
