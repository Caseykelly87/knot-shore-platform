# economic-data-etl canonical pipeline and database load.
#
# One-shot service: migrates the database, reads the simulation engine's
# CSV output (seed 42, and seed 43 as the holdout), builds the four
# canonical parquets and detection_quality.json in the shared canonical
# volume, loads the seed-42 window into Postgres, then exits.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json

WORKDIR /app

# requirements.txt pins the runtime packages to exact versions; test and
# lint tools are in requirements-dev.txt and not installed here. Parquet
# output embeds the pandas and pyarrow versions, so these pins are what
# make the output match the committed canonical files.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The pipeline runs as modules from /app; the rules file is found through
# the working-directory-relative default config/detection_rules.yaml, and
# alembic reads alembic.ini and migrations/ from the same folder.
COPY alembic.ini ./
COPY migrations ./migrations
COPY src ./src
COPY scripts ./scripts
COPY config ./config

# Run as a non-root user. See sim-engine.Dockerfile for why the mount
# point is created and chowned in the image.
RUN useradd --create-home --uid 1000 appuser \
 && mkdir -p /data/canonical \
 && chown -R appuser:appuser /app /data
USER appuser

# Three steps, each stopping the service if it fails (DATABASE_URL comes
# from compose):
# 1. alembic upgrade head creates or updates the schema.
# 2. build_canonical_fixtures.py runs sim_cli, detect_cli (with the
#    promotions file from the sim output) and evaluate_detection.py into
#    a staging folder inside --output-dir, then moves the five files into
#    place. The holdout options run sim_cli and detect_cli on the seed-43
#    tree with the same rules file and add the holdout block to
#    detection_quality.json; the four parquets come from the seed-42 tree.
#    This script does not read the chain from the sim's manifest, so a
#    chain with its own rules file (config/chains/<chain>/) gets it here.
# 3. grocery_cli backfill runs the same ingest, validation and detection
#    code over the seed-42 tree and writes the window to the landing
#    tables in one transaction. It picks the chain's rules from the sim's
#    manifest itself, as the daily job's loads do.
# KS_CHAIN, KS_WINDOW_START and KS_WINDOW_END come from compose; the
# defaults are the reference run.
CMD chain="${KS_CHAIN:-reference-8}"; rules=""; \
    if [ -f "config/chains/$chain/detection_rules.yaml" ]; then \
      rules="--rules-path config/chains/$chain/detection_rules.yaml"; fi; \
    alembic upgrade head \
 && python scripts/build_canonical_fixtures.py \
      --sim-output-root /data/sim-output \
      --output-dir /data/canonical \
      $rules \
      --training-seed 42 \
      --holdout-sim-output-root /data/sim-output-seed43 \
      --holdout-seed 43 \
 && python -m src.grocery_cli backfill \
      --sim-output-root /data/sim-output \
      --start "${KS_WINDOW_START:-2024-01-01}" --end "${KS_WINDOW_END:-2025-12-31}"
