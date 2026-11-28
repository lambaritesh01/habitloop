# syntax=docker/dockerfile:1
# STATUS: UNVALIDATED - written in Phase 2, never built (no container runtime available).
FROM python:3.14-slim AS builder
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY libs libs
COPY services services
RUN uv sync --frozen --no-dev --package habitloop-recommendation

FROM python:3.14-slim
RUN useradd --system --uid 10001 --no-create-home hl
WORKDIR /app
COPY --from=builder /app /app
ENV PATH="/app/.venv/bin:$PATH" HL_ENV=local PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8006
HEALTHCHECK --interval=15s --timeout=4s --retries=3 CMD ["python", "-c", "import urllib.request as u,sys; sys.exit(0 if u.urlopen('http://127.0.0.1:8006/api/recommendation/health/live', timeout=3).status == 200 else 1)"]
CMD ["uvicorn", "hl_recommendation.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8006"]
