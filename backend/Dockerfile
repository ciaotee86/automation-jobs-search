# syntax=docker/dockerfile:1.7
# =============================================================================
# Backend Dockerfile — Python 3.12 Slim Multi-Stage (API, Worker, Scheduler)
# =============================================================================

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel

# Install runtime dependencies first for Docker layer cache efficiency
COPY pyproject.toml README.md ./
RUN python -c "import tomllib; deps = tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']; open('/tmp/requirements.txt', 'w').write('\n'.join(deps) + '\n')" \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# Install local backend package without re-resolving deps
COPY backend ./backend
RUN /opt/venv/bin/pip install --no-cache-dir --no-deps .

# =============================================================================
# Final minimal runtime image (non-root user `app`)
# =============================================================================
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app pyproject.toml README.md ./
COPY --chown=app:app backend ./backend
COPY --chown=app:app infra/scripts/api_entrypoint.sh /app/infra/scripts/api_entrypoint.sh
RUN chmod +x /app/infra/scripts/api_entrypoint.sh

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3)"]

CMD ["/app/infra/scripts/api_entrypoint.sh"]
