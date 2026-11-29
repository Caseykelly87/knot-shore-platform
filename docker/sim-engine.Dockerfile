# Knot Shore grocery simulation engine.
#
# One-shot service: generates the two-year window of daily store and
# department CSV output (2024-01-01 to 2025-12-31, seed 42) into the
# shared sim-output volume, then exits. compose.yml runs the same image a
# second time with seed 43 for the holdout tree.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json

WORKDIR /app

# Install the package editable so knot_shore stays under src/ next to
# seed_data/. The realism layer finds its bundled economic fixture by a
# path relative to the package; a regular install moves the package into
# site-packages and breaks that lookup.
#
# pyproject.toml only sets lower bounds. The numeric libraries are pinned
# here to the versions the committed canonical files were generated with,
# so a fresh build produces the same CSVs.
COPY pyproject.toml ./
COPY src ./src
COPY seed_data ./seed_data
RUN pip install --no-cache-dir -e . \
    numpy==2.5.5 pandas==3.1.1 pyarrow==26.0.1 structlog==26.1.0

# Run as a non-root user. The mount points are created and chowned here
# because an empty named volume takes the ownership of the image
# directory it is mounted over; without this, Docker on Linux creates
# it as root and appuser cannot write. compose.yml mounts
# /data/sim-output-seed43 for the holdout run.
RUN useradd --create-home --uid 1000 appuser \
 && mkdir -p /data/sim-output /data/sim-output-seed43 \
 && chown -R appuser:appuser /app /data
USER appuser

# init writes the dimensions, calendar and promotion schedule; backfill
# writes one folder per date under daily/YYYY/MM/DD/. Both skip files
# that already exist, so on a reused volume this run changes nothing.
# KNOT_SHORE_DB_URL is not set, so realism comes from the bundled fixture.
CMD python -m knot_shore init --seed 42 --output /data/sim-output \
 && python -m knot_shore backfill --seed 42 --start-date 2024-01-01 --days 731 --output /data/sim-output
