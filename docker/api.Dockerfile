# economic-data-api.
#
# Long-running FastAPI service. Compose sets DATABASE_URL, so the grocery
# endpoints read the Postgres landing tables. The five *_PATH variables
# point at the canonical files in the shared volume: the detection report
# is always read from there, and the other four are what the API serves
# if the database stops answering. A file it cannot find falls back to
# the bundled copy.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json

WORKDIR /code

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# uvicorn imports app.main:app from the working directory, and the
# bundled fixtures (GROCERY_FIXTURES_DIR=app/fixtures) resolve relative
# to it.
COPY app ./app

# Run as a non-root user. The canonical volume is mounted read-only, so
# nothing under /data needs to be writable.
RUN useradd --create-home --uid 1000 appuser \
 && chown -R appuser:appuser /code
USER appuser

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
