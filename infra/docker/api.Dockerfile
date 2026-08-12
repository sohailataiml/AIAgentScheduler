# Yuno control plane, ARQ worker, and scheduler all ship from this one image.
# The entry point is chosen per Compose service, so API and workers can never
# drift apart in dependencies or code version.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# --- dependencies ---------------------------------------------------------
# Copied first so the layer is reused whenever only application code changes.
COPY apps/api/requirements.lock.txt ./requirements.lock.txt
RUN pip install -r requirements.lock.txt

# --- application ----------------------------------------------------------
COPY apps/api/pyproject.toml ./pyproject.toml
COPY apps/api/alembic.ini ./alembic.ini
COPY apps/api/alembic ./alembic
COPY apps/api/yuno ./yuno

# Entry points that are not Python modules. Compose runs the two ARQ processes
# as separate services; a host that bills per service can run both from here.
COPY infra/render/run-workers.sh /usr/local/bin/run-workers
RUN chmod +x /usr/local/bin/run-workers

# `--no-deps` keeps the pinned set above authoritative.
RUN pip install --no-deps .

# Run unprivileged: the runtime adapter may spawn external processes, and those
# must never execute as root.
RUN useradd --create-home --uid 10001 yuno && chown -R yuno:yuno /app
USER yuno

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "yuno.main:app", "--host", "0.0.0.0", "--port", "8000"]
