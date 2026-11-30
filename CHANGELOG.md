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
- Screenshot slots for the portal's pages in the README, including a
  detection quality view, and links to the decision records. The image files
  are replaced separately from the README text, so a screenshot may not show
  the current page.
- `CHANGELOG.md`, `CONTRIBUTING.md` and a pull request template.
- A `sim-engine-holdout` service that runs the simulator a second time at
  seed 43 over the same window, into its own `sim-output-seed43` volume.
- A `warehouse` service with its own image (`docker/warehouse.Dockerfile`)
  that runs the ETL's dbt project on DuckDB over the canonical files after
  the ETL succeeds and writes the database file to a `warehouse` volume.
  The API and the portal do not depend on it.
- Acceptance checks for the holdout block of the API's detection report
  (seed 43, 313 of 313 injected store-days caught, no false positives) and
  for the warehouse build's exit code, with dbt's pass count printed.
- The README guard checks that the holdout sim run uses the sim's default
  window.

### Changed

- The simulation engine, ETL, API and portal pins moved to the commits that
  add the holdout evaluation, the dbt warehouse, the holdout fields in the
  API and the holdout display in the portal. The API pin also brings the
  PostgreSQL integration tests and type checking, and the portal pin the
  documentation corrections. The default seed-42 simulation output and the
  four canonical parquet files are unchanged.
- `scripts/acceptance.sh` no longer looks for "Fallback" in the portal's
  home page. It fails if the portal's `/api/health`, `/api/dashboard-summary`,
  `/api/anomalies` or `/api/store-metrics` response carries
  `X-Data-Source: fallback`.
- The ETL runs with `--training-seed 42` and the seed-43 holdout tree, so
  the `detection_quality.json` it writes includes the `holdout` block and
  matches the copy the API bundles.
- The README and decision records 0002, 0005 and 0007 describe the
  holdout run and the warehouse step.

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
