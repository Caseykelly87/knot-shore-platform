# economic-data-etl SQL models (warehouse/).
#
# One-shot service: runs dbt build on DuckDB over the five canonical files
# in the shared canonical volume, read where they sit, writes the DuckDB
# file to the warehouse volume, then exits. The api and the portal do not
# read its output.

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

# Run as a non-root user. dbt writes target/ and logs/ next to
# dbt_project.yml, so /app is owned by appuser. The mount point is
# created and chowned for the reason given in sim-engine.Dockerfile.
RUN useradd --create-home --uid 1000 appuser \
 && mkdir -p /data/warehouse \
 && chown -R appuser:appuser /app /data
USER appuser

WORKDIR /app/warehouse

# compose.yml sets KS_CANONICAL_DIR and KS_DUCKDB_PATH, which
# profiles.yml and models/staging/_sources.yml read. dbt build runs every
# model and test in dependency order and exits non-zero if any fails.
CMD ["dbt", "build", "--profiles-dir", "."]
