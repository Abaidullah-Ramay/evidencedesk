# EvidenceDesk — one image for the API and the Streamlit UI (fixture mode by default; no secrets baked in).
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv

WORKDIR /app

# Dependencies first (cached layer), exactly as locked.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra ui --no-install-project

COPY src ./src
COPY ui ./ui
COPY data/manifest.json ./data/manifest.json
RUN uv sync --frozen --no-dev --extra ui \
    && /app/.venv/bin/evidencedesk seed

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/.runtime \
    && chown -R app:app /app/.runtime
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    EVIDENCEDESK_API_HOST=0.0.0.0 \
    EVIDENCEDESK_UI_HOST=0.0.0.0 \
    EVIDENCEDESK_RUNTIME_DIR=/app/.runtime

EXPOSE 8106 8506

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8106/readyz', timeout=2); sys.exit(0)"

CMD ["evidencedesk", "api"]
