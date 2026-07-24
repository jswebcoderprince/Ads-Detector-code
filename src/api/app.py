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
import time
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.jobs import ScanLauncher, ThreadScanLauncher
from src.api.routers import (
    backup,
    dashboard,
    export,
    notes,
    notifications,
    ops,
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
from src.utils.logger import get_logger
from src.version import __version__

logger = get_logger("api")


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


# Content-Security-Policy tuned for this app's local, single-origin UI. Every
# resource is same-origin (``default-src 'self'``): the only script is the
# vendored ``/static/js/htmx.min.js`` and all HTMX fetches are same-origin.
#
# Pragmatic allowances (Track B "compatible with existing HTMX + inline UI"):
#   * style-src 'unsafe-inline'  -- the templates use inline ``style="..."``
#     attributes throughout.
#   * script-src 'unsafe-inline' 'unsafe-eval' -- HTMX evaluates its ``hx-on``
#     attribute handlers, which a strict policy would block.
# These weaken CSP's XSS mitigation, but output is already encoded on two
# layers (Jinja2 autoescape + HTMLSafeJSONResponse), and tightening the policy
# (nonces / removing 'unsafe-*') is tracked as a future limitation.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "form-action 'self'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)

# Static security response headers applied to every response (API and web).
_SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": _CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
}


def _install_security(app: FastAPI) -> None:
    """Wire same-origin CORS and static security headers.

    CORS is explicit and locked down: no origins are allowed, so no
    ``Access-Control-Allow-Origin`` is ever emitted and cross-origin browser
    calls are refused. Same-origin requests are unaffected (CORS does not apply
    to them). No wildcard, no credentials.

    Security headers are added by a lightweight HTTP middleware so they ride on
    every successful response and every handled-error envelope, for both the
    JSON API and the server-rendered HTMX pages (one shared app instance).
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[],  # deny all cross-origin; never "*"
        allow_credentials=False,
        allow_methods=[],
        allow_headers=[],
    )

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response


def _install_request_logging(app: FastAPI) -> None:
    """Emit one structured log line per request (Phase 6 F5).

    Logs only non-sensitive request metadata -- method, URL *path* (never the
    query string, which can carry search terms), status code, and duration.
    Request bodies, headers, and database contents are never logged. Output
    goes to the existing stdout JSON logger.
    """

    @app.middleware("http")
    async def _log_request(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.info(
            "request",
            extra={
                "context": {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                }
            },
        )
        return response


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
        version=__version__,
        default_response_class=HTMLSafeJSONResponse,
    )
    app.state.db = db
    app.state.config = config
    app.state.scan_launcher = scan_launcher

    _install_security(app)
    _install_request_logging(app)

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
        ops,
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

    @app.exception_handler(Exception)
    async def _unexpected_error(request: Request, exc: Exception):
        # Catch-all for anything the specific handlers above did not claim
        # (more-specific handlers win by exception type, so HTTPException,
        # validation, and RepositoryError still route to their own handlers).
        # The real error is logged server-side; the client gets a generic,
        # non-leaking envelope.
        logger.error(
            "unhandled exception",
            extra={"context": {"path": request.url.path, "error": str(exc)}},
        )
        return HTMLSafeJSONResponse(
            status_code=500,
            content=error_envelope("Internal server error", "INTERNAL_ERROR"),
        )
