# economic-data-etl SQL models (warehouse/).
#
# One-shot service: runs dbt build on Postgres over the grocery landing
# tables, building the staging views and mart tables and running the data
# tests, then exits. compose.yml runs it once, over the frozen window,
# before the daily rehearsal, which builds the marts incrementally
# afterwards; scripts/acceptance.sh runs it again with --full-refresh to
# compare. The api reads the marts when they are current and computes the
# same figures from the landing tables when they are not.

FROM python:3.12-slim

# Usage statistics are off so the build makes no calls outside the stack,
# and colours are off so the log the acceptance script reads is plain text.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    DBT_USE_COLORS=false

WORKDIR /app

# Only the warehouse pins: dbt caps python-dateutil and pathspec below
# what the ETL's requirements.txt pins, so the two sets cannot share one
# environment, and this image needs nothing from the core pipeline.
COPY requirements-warehouse.txt ./
RUN pip install --no-cache-dir -r requirements-warehouse.txt

COPY warehouse ./warehouse

# dbt_project.yml reads the trade-area profiles seed from ../config/profiles,
# the one copy the ETL's Python code also reads.
COPY config/profiles ./config/profiles

# Run as a non-root user. dbt writes target/ and logs/ next to
# dbt_project.yml, so /app is owned by appuser.
RUN useradd --create-home --uid 1000 appuser \
 && chown -R appuser:appuser /app
USER appuser

WORKDIR /app/warehouse

# run_dbt.py splits DATABASE_URL (set by compose) into the KS_PG_*
# variables profiles.yml reads and runs dbt with this folder as the
# profiles directory. dbt build runs every model and test in dependency
# order and exits non-zero if any fails.
CMD ["python", "run_dbt.py", "build"]
