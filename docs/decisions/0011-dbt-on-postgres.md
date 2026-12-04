# 0011. dbt runs on Postgres only

Supersedes the warehouse parts of [0002](0002-files-as-the-interface-between-services.md) and [0007](0007-one-shot-batch-regeneration.md). Partly superseded by [0013](0013-dbt-marts-are-the-serving-layer.md), which says which marts the API reads and when they are built.

## Context

The ETL's dbt project (`services/etl/warehouse/`) builds staging views and mart tables with their data tests. The live system keeps its data in Postgres, and the API reads the serving marts ([0013](0013-dbt-marts-are-the-serving-layer.md)). A second target, DuckDB over the canonical files, would only be worth keeping if the models stayed portable, with dialect differences confined to the sources.

## Decision

dbt targets Postgres only, with the `grocery.*` landing tables as its sources. The models were not portable: the date spine, ISO week functions, integer division and rounding of doubles differ between the two databases, and the ETL's `warehouse/README.md` lists the cases. `warehouse/run_dbt.py` reads the same `DATABASE_URL` as every other command.

In this repository the `warehouse` compose service runs `python run_dbt.py build` against the stack's Postgres once, over the frozen window, before the daily rehearsal; the rehearsal then builds incrementally after each load, and the daily workflow does the same. The acceptance script requires exit 0 from each build and checks the marts' content.

## Consequences

- The marts the API reads are built by the same models the tests cover, on the same database engine.
- A dbt build needs a migrated and loaded Postgres. There is no file-only way to run the warehouse.
- The API does not depend on the marts: it answers from a mart only when it is current and computes the same figures with SQL over the landing tables otherwise, and says which it did (`served_from`). A failed dbt build therefore fails the daily job but leaves the API correct.
- dbt's pins conflict with the ETL's, so dbt keeps its own environment: its own image in compose and its own virtual environment in the workflow.
- dbt drops and recreates the mart tables on every build, so a one-off grant to the API's read-only role would be lost. With `KS_READ_ROLE` set, the build grants that role SELECT on every mart and USAGE on the schema each time. The workflow sets it from a variable; compose sets it to `ks_reader`, a local stand-in, and the acceptance run reads a mart as that role. The landing tables and the run log are granted once at setup, because dbt does not touch them.

## Status notes

- In compose, `ks_reader` is a login role and the api connects as it, with the grants the runbook lists for the production role (`docker/read-role-grants.sql`). The acceptance run reads the marts logged in as that role, and checks that every summary says `served_from: mart` and equals what a second API instance, connected as a role with no grant on the marts, computes from the landing tables.
