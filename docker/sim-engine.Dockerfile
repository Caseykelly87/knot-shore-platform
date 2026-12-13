# Knot Shore grocery simulation engine.
#
# One-shot service: generates the frozen window of daily store and
# department CSV output for one chain (by default reference-8, 2024-01-01
# to 2025-12-31, seed 42) into the shared sim-output volume, then exits.
# compose.yml runs the same image a second time with seed 43 for the
# holdout tree, and sets KS_CHAIN and the window for its other modes.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json

WORKDIR /app

# The sim's own requirements.txt pins its runtime libraries (pyproject.toml
# sets lower bounds only); it is the one list, installed here, in the
# daily image and in both workflows that run the sim. Then the package,
# editable and without dependencies, so knot_shore stays under src/ next
# to seed_data/: the realism layer finds its bundled economic fixture by
# a path relative to the package, and a regular install moves the
# package into site-packages and breaks that lookup.
COPY requirements.txt pyproject.toml ./
COPY src ./src
COPY seed_data ./seed_data
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir --no-deps -e .

# Run as a non-root user. The mount points are created and chowned here
# because an empty named volume takes the ownership of the image
# directory it is mounted over; without this, Docker on Linux creates
# it as root and appuser cannot write. compose.yml mounts
# /data/sim-output-seed43 for the holdout run.
RUN useradd --create-home --uid 1000 appuser \
 && mkdir -p /data/sim-output /data/sim-output-seed43 \
 && chown -R appuser:appuser /app /data
USER appuser

# init writes the chain's dimensions (every store, open or not), the
# calendar and the promotion schedule; backfill writes one folder per
# date under daily/YYYY/MM/DD/, with rows for the stores open that day.
# Both skip files that already exist, so on a reused volume made with the
# same chain and seed this run changes nothing; a volume whose manifest
# names another chain, seed or realism source is refused (exit 2), and
# `docker compose down -v` starts afresh. Realism comes from the bundled
# fixture, the sim's only source. KS_CHAIN, KS_WINDOW_START and KS_WINDOW_DAYS
# choose the chain and the window; the defaults are the reference run.
CMD python -m knot_shore init --chain "${KS_CHAIN:-reference-8}" --seed 42 --output /data/sim-output \
 && python -m knot_shore backfill --chain "${KS_CHAIN:-reference-8}" --seed 42 \
      --start-date "${KS_WINDOW_START:-2024-01-01}" --days "${KS_WINDOW_DAYS:-731}" --output /data/sim-output
