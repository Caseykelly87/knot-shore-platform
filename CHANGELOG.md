# Changelog

All notable changes to this repository are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The submodule
pins are part of this repository, so a pin change is listed as a change.

## [Unreleased]

### Added

- Decision records in `docs/decisions`, with an index, covering the seeded
  simulator, files as the interface between services, the fixtures bundled
  in the API, the portal's two modes, how detection thresholds are derived,
  the repository layout and the one-shot batch run.
- Screenshots of the portal in the README, including a detection quality
  view, and links to the decision records.
- `CHANGELOG.md`, `CONTRIBUTING.md` and a pull request template.

## [1.0.0] - 2026-11-29

### Added

- A compose stack that builds the simulation engine, the ETL, the API and
  the portal from submodules under `services/`, runs the two batch services
  once in order, and serves the portal on port 3000 and the API on port 8000.
- Dockerfiles in `docker/` for the four services. The Python images use
  Python 3.12 with pinned libraries, the portal image uses Node 22, and
  every container runs as a non-root user.
- `scripts/acceptance.sh`, which starts the stack from empty volumes and
  checks that `/health` reports mode `live` and that the 2025 net sales, the
  flag count and the store-day count match the README, through both the API
  and the portal.
- `scripts/check_byte_identity.sh`, which checks that the API's bundled
  fixtures equal the ETL's five canonical files.
- `scripts/check_platform_readme.py`, which checks the README's rule names,
  counts, simulation window, API paths and about-page links against the
  pinned services.
- Workflows for the acceptance run, the byte-identity check and the README
  guard. The first two skip changes that touch only Markdown or `docs/`.

### Changed

- The five canonical files are served live from a shared volume, and the
  API runs without the macro database.
- The simulation runs the two-year window (2024-01-01 to 2025-12-31, seed 42)
  in one backfill.
- The ETL publishes its five files from a staging folder only after every
  step has passed.
