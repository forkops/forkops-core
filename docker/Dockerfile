# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FORKOPS_FEEDBACK=off

WORKDIR /app

# Install forkops-core cleanly with zero Chromium/Playwright or cloud dependencies.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY packages ./packages
COPY sql ./sql
COPY ui/dist ./ui/dist
COPY fixtures/fairharbor ./fixtures/fairharbor
COPY docker ./docker

RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 forkops \
    && chown -R forkops:forkops /app

USER forkops

EXPOSE 8080

CMD ["forkops-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8080"]
