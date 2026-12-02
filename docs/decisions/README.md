# Decision records

Short records of the choices that shape this platform. Each says what the situation was, what I decided, and what it costs. They describe the current code and cite the files that show it.

| Record | Decision |
|---|---|
| [0001](0001-seeded-simulator-as-data-source.md) | A seeded simulator as the data source, with random streams keyed on seed, date, stage and store |
| [0002](0002-files-as-the-interface-between-services.md) | Files as the interface from the simulator to the ETL (partly superseded by 0009 and 0011) |
| [0003](0003-canonical-files-as-api-fixtures.md) | Canonical files copied into the API as fixtures, its fallback when the database is down, guarded by SHA-256 |
| [0004](0004-two-portal-modes.md) | Static fixtures on the public site, live proxying in the local stack |
| [0005](0005-thresholds-from-clean-store-days.md) | Detection thresholds derived from clean store-days, and what the quality report shows |
| [0006](0006-one-repository-per-service.md) | One repository per service, joined by submodule pins |
| [0007](0007-one-shot-batch-regeneration.md) | One-shot batch regeneration in the compose stack (partly superseded by 0009 and 0011) |
