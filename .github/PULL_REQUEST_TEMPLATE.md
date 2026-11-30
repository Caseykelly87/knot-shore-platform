## What changed

<!-- The files, pins or settings this pull request touches. -->

## Why

<!-- The problem or goal. Link an issue if there is one. -->

## How it was verified

<!-- The commands you ran and their results. For a pin change, say whether
`bash scripts/acceptance.sh` passed from empty volumes. -->

- [ ] `python3 scripts/check_platform_readme.py`
- [ ] `bash scripts/check_byte_identity.sh`
- [ ] `python3 services/api/scripts/check_etl_contract.py services/etl`
- [ ] `bash scripts/acceptance.sh` (needed when a pin, the compose file or a Dockerfile changes)

## Notes for the reviewer

<!-- Anything that needs a decision, a follow-up or a manual step. -->
