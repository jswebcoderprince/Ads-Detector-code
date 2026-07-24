"""Entrypoint: run the full app (JSON API + HTMX UI) with uvicorn.

    python -m src.web            # uses config.default.yaml / .env
    DATABASE_PATH=... python -m src.web

Kept tiny so ``create_full_app`` remains the single wiring point.
"""

from __future__ import annotations

import uvicorn

from src.services.tag_seed import seed_default_tags
from src.web.app import create_full_app

app = create_full_app()
# Seed default tags on a fresh install (no-op once any tag exists). Done here,
# at the entrypoint, rather than in the app factory so the API/tests start with
# an empty tag set unless they seed explicitly.
seed_default_tags(app.state.db)


def main() -> None:
    # Server binding and log level come from Config (Phase 6 F1), read from the
    # same config the app was built with (on app.state), so a container can bind
    # 0.0.0.0 via APP_HOST without a code change. Defaults keep the previous
    # local behavior (127.0.0.1:8000, warning).
    config = app.state.config
    uvicorn.run(
        app,
        host=config.app_host,
        port=config.app_port,
        log_level=config.app_log_level.lower(),
    )


if __name__ == "__main__":
    main()
