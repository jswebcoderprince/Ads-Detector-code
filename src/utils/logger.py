"""Structured, leveled logging shared across all Ads Detector modules.

Per docs/LOGGING.md, every log entry is JSON-formatted and includes a
timestamp, level, module/component name, message, and relevant contextual
identifiers (e.g. ``domain``, ``scan_session_id``). Log level is driven by
``Config.app_log_level`` rather than hardcoded per module.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any


class JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "module": record.name,
            "message": record.getMessage(),
        }

        context = getattr(record, "context", None)
        if context:
            payload["context"] = context

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


def get_logger(module_name: str, level: str = "INFO") -> logging.Logger:
    """Return a module-scoped logger configured for structured JSON output.

    Args:
        module_name: Component name, e.g. ``"database"``, ``"csv_processor"``.
        level: Minimum severity to emit (DEBUG/INFO/WARNING/ERROR/CRITICAL).

    A logging failure (e.g. inability to write output) must never crash the
    application; the standard library's stream handler already falls back
    safely, and we deliberately avoid file handlers here to keep that
    guarantee simple for this foundation layer.
    """
    logger = logging.getLogger(module_name)

    if not logger.handlers:
        handler = logging.StreamHandler(stream=sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.propagate = False

    try:
        logger.setLevel(level.upper())
    except (ValueError, AttributeError):
        logger.setLevel(logging.INFO)

    return logger


def log_with_context(
    logger: logging.Logger, level: int, message: str, **context: Any
) -> None:
    """Emit a log entry with structured contextual fields.

    Example:
        log_with_context(logger, logging.INFO, "scan started",
                          domain="example.com", scan_session_id=42)
    """
    logger.log(level, message, extra={"context": context})
