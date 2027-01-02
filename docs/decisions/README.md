# Decision records

Short records of the choices that shape this platform. Each says what the situation was, what I decided, and what it costs. Each describes the decision as it was made and cites the files that showed it. When later work changed part of a decision, a note at the top of the record says which part and where the current rule is; the rest still holds.

| Record | Decision |
|---|---|
| [0001](0001-seeded-simulator-as-data-source.md) | A seeded simulator as the data source, with random streams keyed on seed, date, stage and store |
| [0002](0002-files-as-the-interface-between-services.md) | Files as the interface from the simulator to the ETL (partly superseded by 0009 and 0011) |
| [0003](0003-canonical-files-as-api-fixtures.md) | Canonical files copied into the API as fixtures, its fallback when the database is down, guarded by SHA-256 |
| [0004](0004-two-portal-modes.md) | Bundled fixtures offline; cached pages from the API online, revalidated after each load |
| [0005](0005-thresholds-from-clean-store-days.md) | Detection thresholds derived from clean store-days, and what the quality report shows (extended by 0012) |
| [0006](0006-one-repository-per-service.md) | One repository per service, joined by submodule pins |
| [0007](0007-one-shot-batch-regeneration.md) | One-shot batch regeneration in the compose stack (partly superseded by 0009 and 0011) |
| [0008](0008-hosting-on-free-tiers.md) | Hosting the live system on Vercel, Cloud Run, Neon and GitHub Actions free tiers, and not on GitHub Pages |
| [0009](0009-daily-pipeline-design.md) | The daily pipeline: one transform path, landing tables that keep duplicates, gap-fill and a non-blocking macro refresh (its landing key sentence replaced by 0020) |
| [0010](0010-sim-on-bundled-economic-fixture.md) | The simulator stays on its bundled economic fixture (now its only source) |
| [0011](0011-dbt-on-postgres.md) | dbt runs on Postgres only, granting the marts to the API's read role |
| [0012](0012-dated-threshold-revision.md) | Detection thresholds revised from 2026-01-01, and how the drift was noticed |
| [0013](0013-dbt-marts-are-the-serving-layer.md) | Every `/summary/*` endpoint reads a dbt mart, and says which source answered (partly supersedes 0011) |
| [0014](0014-offline-mode-replays-captured-api-responses.md) | The portal's offline mode replays the API's captured responses (supersedes the offline half of 0004) |
| [0015](0015-the-chain-is-data-not-code.md) | The chain is data, not code: chain files, open dates, one `KS_CHAIN` setting (implemented) |
| [0016](0016-cloud-scheduler-dispatches-the-daily-run.md) | Cloud Scheduler dispatches the daily run at a fixed time; GitHub's cron stays as the backup |
| [0017](0017-switch-the-live-chain-through-a-rebuilt-branch.md) | The live chain is switched by building its history in a Neon branch, checking it through an untrafficked API revision and pointing the settings at it |
| [0018](0018-nightly-bigquery-export.md) | Each night a separate, non-fatal job copies the database to BigQuery with batch loads and builds same-store sales there, every query capped in bytes billed |
| [0019](0019-signed-in-triage-on-the-portal-subdomain.md) | Signed-in exception triage: Clerk on the portal's subdomain only, state in Postgres under row-level security with a trigger-written audit log, one API entry point, a sandbox-only demo |
| [0020](0020-landing-keys-without-a-department-natural-key.md) | Unique keys on the landing tables: store-day, flag and row position; department rows keep the sim's exact duplicates and get no natural key |
| [0021](0021-per-rule-detection-floors-and-a-time-based-holdout.md) | A floor per detection rule that blocks the build on both seeds, a time-based holdout on the year after the last fit that is shown but never blocks, the labor band left unrefit until 2027 data, and the live history detected again only through a dry-run-first workflow |
