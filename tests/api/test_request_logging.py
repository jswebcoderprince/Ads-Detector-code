"""Request-logging middleware tests (Phase 6 F5).

Verify that each request emits structured metadata and that sensitive data
(query strings, bodies) never reaches the logs.
"""

from __future__ import annotations

import logging


def _capture_api_logs():
    records: list[logging.LogRecord] = []

    class _Cap(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("api")
    handler = _Cap()
    logger.addHandler(handler)
    return logger, handler, records


def test_request_is_logged_with_metadata(client) -> None:
    logger, handler, records = _capture_api_logs()
    try:
        client.get("/health")
    finally:
        logger.removeHandler(handler)

    reqs = [r for r in records if r.getMessage() == "request"]
    assert reqs, "no request log emitted"
    ctx = getattr(reqs[-1], "context", {})
    assert {"method", "path", "status_code", "duration_ms"} <= set(ctx)
    assert ctx["method"] == "GET"
    assert ctx["path"] == "/health"
    assert ctx["status_code"] == 200
    assert isinstance(ctx["duration_ms"], (int, float))


def test_request_log_excludes_query_string(client) -> None:
    logger, handler, records = _capture_api_logs()
    try:
        client.get("/health?token=SUPERSECRET&password=hunter2")
    finally:
        logger.removeHandler(handler)

    reqs = [r for r in records if r.getMessage() == "request"]
    assert reqs
    ctx = getattr(reqs[-1], "context", {})
    # Path only -- the query string (which can carry secrets/search terms) is
    # never logged.
    assert ctx["path"] == "/health"
    assert "SUPERSECRET" not in str(ctx)
    assert "hunter2" not in str(ctx)
