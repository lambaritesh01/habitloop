# syntax=docker/dockerfile:1
# STATUS: UNVALIDATED - never built (no container runtime so far). One image for the migration job, the event-pipeline
# loops, the occurrence scheduler and the emulator-init job: every module they run lives in a workspace package.
FROM python:3.14-slim AS builder
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
RUN pip install --no-cache-dir uv==0.9.5
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY libs libs
COPY services services
COPY scripts/deploy scripts/deploy
COPY scripts/dev/seed_history.py scripts/dev/seed_history.py
COPY infra/db infra/db
RUN uv sync --frozen --no-dev --all-packages && uv pip install --python /app/.venv/bin/python --no-cache "pytest>=8"  # the synthetic-history seeder uses the shared test helpers

FROM python:3.14-slim
RUN useradd --system --uid 10001 --no-create-home hl
WORKDIR /app
COPY --from=builder /app /app
ENV PATH="/app/.venv/bin:$PATH" HL_ENV=local PYTHONUNBUFFERED=1
USER 10001
