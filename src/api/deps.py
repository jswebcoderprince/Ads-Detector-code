"""FastAPI dependency providers.

Shared, request-independent objects (the database handle, the loaded config,
the detection engine, the scan launcher) live on ``app.state`` and are created
once in :func:`create_app`. These provider functions expose them to routers
via ``Depends`` so that routers never construct a ``Database`` or read config
directly -- consistent with CONFIGURATION.md ("a centralized configuration
object accessible to all modules, rather than each module reading ...
independently") and keeping every route testable with an injected app.
"""

from __future__ import annotations

from fastapi import Request

from src.core.config import Config
from src.database.connection import Database


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_config(request: Request) -> Config:
    return request.app.state.config


def get_scan_launcher(request: Request):
    """The object that starts/stops background scans (see api/jobs.py)."""
    return request.app.state.scan_launcher
