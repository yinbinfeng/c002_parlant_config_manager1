# syntax=docker/dockerfile:1

FROM python:3.11.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt

RUN pip install --upgrade pip \
    && pip install -r /app/requirements.txt

COPY . /app

# .dockerignore excludes host output/; create a writable tree for pipeline copies and step logs.
# Mount a volume or emptyDir here in Kubernetes (e.g. mountPath: /app/output) when using readOnlyRootFilesystem.
RUN mkdir -p /app/output/parlantmanager_api_runs \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && chown -R app:app /app

VOLUME ["/app/output"]

# After each question-confirm run, copy pipeline artifacts under /app/output/parlantmanager_api_runs (see step3_service).
# Override in the pod to disable: PARLANTMANAGER_PERSIST_ARTIFACTS=0
ENV PARLANTMANAGER_PERSIST_ARTIFACTS=1

USER app

EXPOSE 8008

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import sys, urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8008/docs', timeout=3); sys.exit(0 if r.status == 200 else 1)"

ENV UVICORN_WORKERS=1

CMD ["sh", "-c", "exec python -m uvicorn parlantmanagerapi.app:app --host 0.0.0.0 --port 8008 --workers ${UVICORN_WORKERS}"]
