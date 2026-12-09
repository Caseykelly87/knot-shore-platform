# 0003. Canonical files copied into the API as fixtures

## Context

The API is useful on its own only if it has data. Requiring the simulator, the ETL and a database to run first would make a fresh clone of the API repository serve nothing, and would leave the API with nothing to answer from when its database is down.

## Decision

The API repository carries the five canonical files in `services/api/app/fixtures/`, built by the ETL's own script for the chain the live site serves (knot-shore since the chain-aware release; the ETL's committed files are the reference chain's, its regression baseline). The API serves the Postgres landing tables when `DATABASE_URL` is set and they have rows, and the files otherwise: when no database is configured, or it is unreachable or empty. A database that answers but is busy gets a 503 with `Retry-After`, not the files, so a slow moment never shows the frozen window as if it were current. Each file resolves on its own: if its `*_PATH` setting points at an existing file the API uses it, and otherwise the bundled copy. `/health` and `/freshness` report the source (`database` or `fixture`) and, for a fixture, the reason. The detection report is always a file.

Copying invites drift, so the copy is guarded by SHA-256. `services/api/tests/test_etl_contract.py` pins the hash of each file as computed on the ETL side and checks every bundled fixture against it. `scripts/check_byte_identity.sh` in this repository fails on a missing or extra file in either set and, with `--rebuild`, generates each chain from the pinned simulator and builds it with the pinned ETL, then compares the result byte for byte with the copy committed for that chain: the reference chain with the ETL's files, the API's chain with the API's. The JSON report is compared after line endings are normalised, because Windows checkouts rewrite them; parquet is compared as is. The `byte-identity` workflow runs the script both ways. On the frozen window the API returns identical payloads from either source, which the API's own tests check.

## Consequences

- The API starts and answers correctly with no pipeline and no database, and keeps answering, from the frozen window, when its database is down.
- A regeneration of the canonical data has to be copied into the API as a deliberate step, and the portal's JSON fixtures regenerated from it. The guard fails until that is done, which is the point.
- The repository holds binary files that change as a whole, so its history grows with every regeneration.
- The guard proves the copies are identical. It does not prove the data is right; the acceptance run's database check compares the loaded tables with the same files.
- A fallback still answers 200, so a stack serving fixtures can look healthy. The acceptance script therefore asserts source `database`, not only HTTP 200.
