# The runtime only needs the virtual environment, application and migration history.
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
WORKDIR /app

FROM base AS dependencies
COPY requirements.txt requirements-api.txt ./
RUN python -m venv /opt/venv && pip install --no-cache-dir -r requirements-api.txt && pip check

FROM base
COPY --from=dependencies /opt/venv /opt/venv
COPY *.py alembic.ini ./
COPY routers routers
COPY alembic alembic
RUN mkdir /locks && chown 10001:10001 /locks
ENV REVIEW_LOCK_FILE=/locks/.review.lock
USER 10001:10001
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers","--timeout-graceful-shutdown","25"]
