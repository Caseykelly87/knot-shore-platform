# 0017. Switch the live chain through a rebuilt Neon branch

Status: accepted. The steps are in the runbook, "Switching the live chain". Builds on [0015](0015-the-chain-is-data-not-code.md), the hosting in [0008](0008-hosting-on-free-tiers.md) and the daily job in [0009](0009-daily-pipeline-design.md).

## Context

The live database holds the reference chain's history from 2024-01-01, extended by the daily job. The live site is to show the knot-shore chain instead. The two chains share store ids 1 to 8 with identical figures but differ everywhere else, and every daily load reads a year of earlier rows for detection, so the new chain needs its whole history, not a history that switches chains on some date. The ETL refuses to load a chain other than the one the database's runs recorded, and the job refuses a chain other than `KS_CHAIN` before generating anything.

Three ways were possible: reload the production database in place; create a second Neon project; or build the new history in a branch of the production database and point the live settings at the branch.

## Decision

Build the knot-shore history in a Neon branch of production, check it through an API revision that takes no traffic, then point the live settings at the branch:

- The branch is a copy of production (schemas, roles and their passwords, grants, macro series). Its grocery tables, run log and marts are cleared by one SQL script before the load, so the chain guards see an empty database.
- The history is built by this repository's own workflow, dispatched with `target=cutover`: a GitHub environment that holds the branch's direct URL and `KS_CHAIN=knot-shore`. That run migrates, generates, loads and builds, and touches nothing live. The connection strings are entered by the owner in the GitHub and Google Cloud consoles; the commands an agent runs carry only names and flags.
- A Cloud Run revision tagged `cutover`, with no traffic, reads the branch through its own secret, so the API's answers on the new data are checked before anyone sees them.
- The switch is a change of two secret values (GitHub `DATABASE_URL_DIRECT`, Secret Manager `DATABASE_URL`), the production environment's `KS_CHAIN`, and a new API revision. The portal serves its bundled pages, which already hold knot-shore, for the minutes in between.
- The old branch is kept, unwritten, until seven daily runs in a row on the new one succeeded; pointing the settings back is the rollback.

## Consequences

- Nothing in production is changed or deleted until the switch, and the switch is reversible without restoring anything: Neon's 6-hour history window on the Free plan could not cover a problem found days later, but the old branch can.
- Two branches use the project's storage (about 74 MB for knot-shore through 2026-12-08 in a local rehearsal, under the Free plan's 1 GB) and compute hours while both are active; the old one is idle after the switch.
- The new branch's run history starts with the backfill run. The reference chain's live run history stays only in the old branch, and is lost when it is deleted; its grocery data can be rebuilt from code.
- The order is fixed: the API release that reads the new schema must be live before the ETL's first build on it, which in practice means before this repository's re-pin is merged.
- A manual dispatch can now pick its environment. Only `production` and `cutover` are offered, scheduled runs always load production, and a cutover run skips every step that talks to the live API or portal.
