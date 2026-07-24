"""Operational endpoints (Phase 6 F2): liveness, readiness, version.

These support container orchestration and monitoring. They add no business
logic and no new tables -- ``/ready`` performs a lightweight read against the
existing database handle to confirm connectivity. All responses use the
standard ``{status, message, data}`` / error envelope.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from src.api.deps import get_db
from src.api.schemas import envelope, error_envelope
from src.database.connection import Database
from src.version import __version__

router = APIRouter(tags=["ops"])


@router.get("/health")
def health() -> dict:
    """Liveness: the process is up and serving. No dependencies checked."""
    return envelope({"status": "ok"}, "Service healthy")


@router.get("/ready")
def ready(db: Database = Depends(get_db)):
    """Readiness: confirm the database connection is usable.

    Returns 200 with ``{database: "ok"}`` when a trivial query succeeds, or a
    503 error envelope when the database cannot be reached -- the signal an
    orchestrator uses to hold traffic until the app is truly ready. The 503
    body is a fixed string (no user input), so a plain JSON response is safe.
    """
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        return JSONResponse(
            status_code=503,
            content=error_envelope("Database not available", "NOT_READY"),
        )
    return envelope({"database": "ok"}, "Service ready")


@router.get("/version")
def version() -> dict:
    """Return the running application version."""
    return envelope({"version": __version__}, "Version")
