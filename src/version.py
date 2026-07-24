"""Single source of truth for the application version (Phase 6 F2).

Import ``__version__`` wherever the running version is needed (FastAPI
metadata, the ``/version`` endpoint) instead of hardcoding a string in
several places. Keep this in sync with the release tag and ``pyproject.toml``.
"""

from __future__ import annotations

__version__ = "0.5.0"
