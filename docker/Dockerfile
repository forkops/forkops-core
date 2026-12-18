# syntax=docker/dockerfile:1.7
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FORKOPS_FEEDBACK=off

WORKDIR /app

# Install forkops-core cleanly with hash-pinned runtime dependencies and zero Chromium/Playwright or cloud deps.
COPY pyproject.toml README.md LICENSE requirements.lock ./
COPY src ./src
COPY packages ./packages
COPY sql ./sql
COPY ui/dist ./ui/dist
COPY fixtures/fairharbor ./fixtures/fairharbor
COPY docker ./docker

RUN pip install --no-cache-dir --require-hashes -r requirements.lock \
    && pip install --no-cache-dir --no-deps . \
    && useradd --create-home --uid 10001 forkops \
    && chown -R forkops:forkops /app

USER forkops

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"]

CMD ["forkops-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8080"]
