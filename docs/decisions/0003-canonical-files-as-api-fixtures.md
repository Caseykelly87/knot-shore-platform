# 0003. Canonical files copied into the API as fixtures

## Context

The API is useful on its own only if it has data. Requiring the simulator and the ETL to run first would make a fresh clone of the API repository serve nothing, and would make the public site depend on a running pipeline.

## Decision

The API repository carries a copy of the five canonical files in `services/api/app/fixtures/`. Each file resolves on its own: if its `*_PATH` setting points at an existing file the API uses it and reports source `live`, and otherwise it uses the bundled copy and reports `fixture` (`services/api/app/core/config.py`, `grocery_file`). `/health` reports each file's source and an overall mode of `live`, `mixed` or `fixture`.

Copying invites drift, so the copy is guarded by SHA-256. `services/api/tests/test_etl_contract.py` pins the hash of each file as computed on the ETL side and checks every bundled fixture against it. `scripts/check_byte_identity.sh` in this repository compares the API's copies with the ETL's committed canonical files byte for byte, and fails on a missing or extra file. The JSON report is compared after line endings are normalised, because Windows checkouts rewrite them; parquet is compared as is. The `byte-identity` workflow runs the script.

## Consequences

- The API starts and answers correctly with no pipeline, and the public portal's data traces back to the same files.
- A regeneration of the canonical data has to be copied into the API as a deliberate step, and the portal's JSON fixtures regenerated from it. The guard fails until that is done, which is the point.
- The repository holds binary files that change as a whole, so its history grows with every regeneration.
- The guard proves the copies are identical. It does not prove the data is right.
- Mode `mixed` is a real state, and a stack that falls into it still answers requests. The acceptance script therefore asserts mode `live`, not only HTTP 200.
