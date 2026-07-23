"""Entrypoint: run the full app (JSON API + HTMX UI) with uvicorn.

    python -m src.web            # uses config.default.yaml / .env
    DATABASE_PATH=... python -m src.web

Kept tiny so ``create_full_app`` remains the single wiring point.
"""

from __future__ import annotations

import uvicorn

from src.web.app import create_full_app

app = create_full_app()


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
