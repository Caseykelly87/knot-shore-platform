# economic-data-etl canonical pipeline.
#
# One-shot service: reads the simulation engine's CSV output (seed 42,
# and seed 43 as the holdout), builds the four canonical parquets and
# detection_quality.json in the shared canonical volume, then exits.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json

WORKDIR /app

# requirements.txt pins every package to an exact version, runtime and
# test tools in one file. Parquet output embeds the pandas and pyarrow
# versions, so these pins are what make the output match the committed
# canonical files.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The pipeline runs as modules from /app; the rules file is found through
# the working-directory-relative default config/detection_rules.yaml.
COPY src ./src
COPY scripts ./scripts
COPY config ./config

# Run as a non-root user. See sim-engine.Dockerfile for why the mount
# point is created and chowned in the image.
RUN useradd --create-home --uid 1000 appuser \
 && mkdir -p /data/canonical \
 && chown -R appuser:appuser /app /data
USER appuser

# build_canonical_fixtures.py runs sim_cli, detect_cli (with the
# promotions file from the sim output) and evaluate_detection.py into a
# staging folder inside --output-dir, then moves the five files into
# place. It exits non-zero if any step fails. The holdout options run
# sim_cli and detect_cli on the seed-43 tree with the same rules file and
# add the holdout block to detection_quality.json; the four parquets come
# from the seed-42 tree only.
CMD python scripts/build_canonical_fixtures.py \
 --sim-output-root /data/sim-output \
 --output-dir /data/canonical \
 --training-seed 42 \
 --holdout-sim-output-root /data/sim-output-seed43 \
 --holdout-seed 43
