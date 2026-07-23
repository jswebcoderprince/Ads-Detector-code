"""FastAPI application factory (API_SPECIFICATION.md).

``create_app`` wires shared state onto ``app.state`` (database, config,
detection engine, scan launcher), mounts the routers, and installs exception
handlers so that *every* response -- success or error -- uses the documented
envelope: ``{status, message, data}`` on success, ``{status, message,
error_code}`` on error.

No authentication is configured: the platform is a single-user, locally
deployed tool (PROJECT_SCOPE.md, KNOWN_LIMITATIONS.md §8), so there are no
authorization boundaries between users. External API access with API keys is
listed as a future enhancement in API_SPECIFICATION.md §16, not this phase.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.api.jobs import ScanLauncher, ThreadScanLauncher
from src.api.routers import (
    backup,
    dashboard,
    export,
    notes,
    notifications,
    results,
    scans,
    settings,
    tags,
    websites,
)
from src.api.schemas import error_envelope
from src.core.config import Config, load_config
from src.database.connection import Database
from src.database.repository import RepositoryError


class HTMLSafeJSONResponse(JSONResponse):
    """JSON response that escapes ``<``, ``>``, ``&`` as ``\\uXXXX``.

    Defense-in-depth for FR-015 / UI-UX XSS safety: user-entered notes and tags
    are returned faithfully (a JSON parser decodes the escapes back to the
    original text), but the *raw bytes on the wire* never contain a ``<script>``
    boundary, so even if a response were mishandled as HTML it could not form a
    live tag. The template layer additionally autoescapes on render.
    """

    def render(self, content: Any) -> bytes:
        text = json.dumps(content, ensure_ascii=False, allow_nan=False, default=str)
        text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        return text.encode("utf-8")


# Maps an HTTP status to the documented machine-readable error_code.
_ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    500: "INTERNAL_ERROR",
}


def _default_launcher(db: Database, config: Config) -> ScanLauncher:
    """Build the real threaded launcher, deferring heavy imports until used."""
    from src.scanner.queue_runner import build_runner
    from src.services.settings import SettingsService

    def runner_factory():
        # Resolve the effective scanner/detection tuning at each scan start, so
        # a settings change made in the UI takes effect on the next scan
        # without a restart. env/.env still win over any stored setting.
        params = SettingsService(db).effective_scan_params(config)
        return build_runner(
            db=db,
            ruleset_path=config.detection_ruleset_path,
            user_agent=config.scanner_user_agent,
            timeout_seconds=params["timeout_seconds"],
            max_concurrent_scans=params["max_concurrent_scans"],
            high_threshold=params["high_threshold"],
            medium_threshold=params["medium_threshold"],
            allow_http_fallback=config.scanner_allow_http_fallback,
        )

    return ThreadScanLauncher(runner_factory)


def create_app(
    db: Optional[Database] = None,
    config: Optional[Config] = None,
    scan_launcher: Optional[ScanLauncher] = None,
    launcher_factory: Optional[Callable[[Database, Config], ScanLauncher]] = None,
) -> FastAPI:
    """Build the API app.

    All collaborators are injectable so tests can supply an in-memory database
    and a fake scan launcher (no threads, no browser). In production, call with
    no arguments and the real config/database/launcher are constructed.
    """
    config = config or load_config()
    if db is None:
        db = Database(database_path=config.database_path)
        db.initialize()

    if scan_launcher is None:
        factory = launcher_factory or _default_launcher
        scan_launcher = factory(db, config)

    app = FastAPI(
        title="Ads Detector API",
        version="0.3.0",
        default_response_class=HTMLSafeJSONResponse,
    )
    app.state.db = db
    app.state.config = config
    app.state.scan_launcher = scan_launcher

    for module in (
        dashboard,
        results,
        websites,
        scans,
        notes,
        tags,
        export,
        settings,
        backup,
        notifications,
    ):
        app.include_router(module.router)

    _install_error_handlers(app)
    return app


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def _http_error(_request, exc: HTTPException):
        code = _ERROR_CODES.get(exc.status_code, "ERROR")
        return HTMLSafeJSONResponse(
            status_code=exc.status_code,
            content=error_envelope(str(exc.detail), code),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request, exc: RequestValidationError):
        # Compact, non-technical summary of the first validation problem.
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = first.get("msg", "Invalid request.")
        if loc:
            message = f"{loc}: {message}"
        return HTMLSafeJSONResponse(
            status_code=422,
            content=error_envelope(message, "VALIDATION_ERROR"),
        )

    @app.exception_handler(RepositoryError)
    async def _repository_error(_request, exc: RepositoryError):
        return HTMLSafeJSONResponse(
            status_code=500,
            content=error_envelope(str(exc), "DATABASE_ERROR"),
        )
