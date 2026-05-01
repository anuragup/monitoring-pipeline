# ── Build stage ───────────────────────────────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.12-slim

LABEL org.opencontainers.image.title="github-data-pipeline"
LABEL org.opencontainers.image.description="Fetches GitHub API data and loads it into PostgreSQL, with OTel observability"

# Copy installed packages from builder
COPY --from=builder /install /usr/local

WORKDIR /app
COPY *.py ./

# Run as non-root
RUN useradd -m -u 1001 pipeline
USER pipeline

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

ENTRYPOINT ["python", "main.py"]
