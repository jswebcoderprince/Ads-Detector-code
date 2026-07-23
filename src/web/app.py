"""Full application: JSON API + server-rendered HTMX frontend (PHASE3_DECISIONS D-2).

``create_full_app`` builds the FastAPI API (``src.api.app.create_app``) and
then layers the web UI on top of the *same* app and ``app.state`` — one
process, one database handle, no separate frontend build system.

The frontend renders with Jinja2 (autoescape on for ``.html``) and reuses the
existing services and repositories for all logic; templates only display data.
Interactive updates use HTMX to fetch HTML fragments from the web routes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.api.app import create_app
from src.core.config import Config
from src.database.connection import Database
from src.web.views import router as web_router

_WEB_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _WEB_DIR / "templates"
_STATIC_DIR = _WEB_DIR / "static"


def create_full_app(
    db: Optional[Database] = None,
    config: Optional[Config] = None,
    **kwargs,
) -> FastAPI:
    app = create_app(db=db, config=config, **kwargs)

    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    # Jinja2 enables autoescape for .html/.xml by default; make it explicit so
    # a template rename can never silently disable output encoding (XSS guard).
    templates.env.autoescape = True
    app.state.templates = templates

    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
    app.include_router(web_router)

    return app
