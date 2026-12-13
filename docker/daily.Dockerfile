# The daily job, as one image: the simulation engine, the ETL and dbt in
# three virtual environments, as the daily-pipeline workflow installs them
# on its runner, plus the platform's job script. compose.yml runs it once
# as the daily service to rehearse the job against the local database,
# dbt build included.
#
# Build context: services/etl. compose.yml adds two named contexts:
# sim-engine (services/sim-engine) and platform-scripts (scripts/).

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LOG_FORMAT=json

# The sim's runtime pins from its own requirements.txt, then the sim
# itself, editable and without dependencies, so the realism layer finds
# its bundled economic fixture next to the package (see
# sim-engine.Dockerfile).
COPY --from=sim-engine requirements.txt pyproject.toml /app/sim/
COPY --from=sim-engine src /app/sim/src
COPY --from=sim-engine seed_data /app/sim/seed_data
RUN python -m venv /opt/sim \
 && /opt/sim/bin/pip install -r /app/sim/requirements.txt \
 && /opt/sim/bin/pip install --no-deps -e /app/sim

# The ETL's runtime pins only, then the code the job runs: migrations,
# the grocery commands and the detection rules.
COPY requirements.txt /app/etl/requirements.txt
RUN python -m venv /opt/etl \
 && /opt/etl/bin/pip install -r /app/etl/requirements.txt
COPY alembic.ini /app/etl/alembic.ini
COPY migrations /app/etl/migrations
COPY src /app/etl/src
COPY config /app/etl/config

# dbt in its own environment: its pins conflict with the ETL's. The
# warehouse project is the one the warehouse service builds from.
COPY requirements-warehouse.txt /app/etl/requirements-warehouse.txt
RUN python -m venv /opt/dbt \
 && /opt/dbt/bin/pip install -r /app/etl/requirements-warehouse.txt
COPY warehouse /app/etl/warehouse

COPY --from=platform-scripts daily_job.py rehearse_daily_job.sh check_db_matches_canonical.py check_mart_matches_landing.py rehearsal_figures.py /app/scripts/

RUN useradd --create-home --uid 1000 appuser \
 && chown -R appuser:appuser /app
USER appuser

# The sim reads only its bundled economic fixture (it ignores
# KNOT_SHORE_DB_URL with a warning); nothing here sets that variable, and
# daily_job.py removes it from the sim's environment as well.
# dbt makes no calls outside the stack and writes plain text to the log
# the acceptance script reads.
ENV ETL_DIR=/app/etl \
    ETL_PYTHON=/opt/etl/bin/python \
    SIM_PYTHON=/opt/sim/bin/python \
    DBT_PYTHON=/opt/dbt/bin/python \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    DBT_USE_COLORS=false

WORKDIR /app
CMD ["bash", "/app/scripts/rehearse_daily_job.sh"]
