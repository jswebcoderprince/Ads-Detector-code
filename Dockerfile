# Ads Detector -- deployment image (Phase 6 F3).
#
# Runs the full application (JSON API + HTMX UI) with Playwright/Chromium
# available for scanning. Single-process, SQLite, local-first. The container
# binds 0.0.0.0 internally (APP_HOST below) so the published port works; only
# expose that port to trusted networks (there is no authentication -- see
# docs/DEPLOYMENT.md).

FROM python:3.12-slim

# - PLAYWRIGHT_BROWSERS_PATH: install browsers to a shared, world-readable path
#   so the non-root runtime user can launch Chromium.
# - APP_HOST/APP_PORT: read by the entrypoint (Phase 6 F1); 0.0.0.0 publishes
#   the port inside the container only.
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000

WORKDIR /app

# Runtime dependencies. Kept in sync with pyproject.toml [project.dependencies]
# (pyproject remains the source of truth). Installed before app code so this
# layer is cached across source changes.
RUN pip install --upgrade pip \
    && pip install \
        "pandas>=2.2" \
        "PyYAML>=6.0" \
        "python-dotenv>=1.0" \
        "playwright>=1.44" \
        "fastapi>=0.110" \
        "uvicorn>=0.29" \
        "jinja2>=3.1" \
        "python-multipart>=0.0.9"

# Chromium + its OS dependencies. `--with-deps` needs root; browsers land in
# the shared path, which we then make readable by the runtime user.
RUN playwright install --with-deps chromium \
    && chmod -R a+rx /ms-playwright

# Application code and checked-in defaults.
COPY src ./src
COPY config.default.yaml ./

# Persisted data (SQLite DB, backups, exports) lives here; mounted as a volume
# by docker-compose so it survives container replacement.
RUN mkdir -p /app/data/backups /app/data/exports

# Run as a non-root user that owns the app and data (no privileged mode needed).
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# Starts uvicorn via the entrypoint, which reads APP_HOST/APP_PORT/APP_LOG_LEVEL
# from Config.
CMD ["python", "-m", "src.web"]
