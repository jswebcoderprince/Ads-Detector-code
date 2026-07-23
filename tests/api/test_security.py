"""Security hardening tests (Phase 5, Track B): headers, CORS, generic 500."""

from __future__ import annotations

from fastapi.testclient import TestClient

_EXPECTED_HEADERS = {
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
}


# --- Security headers -------------------------------------------------------


def test_api_response_has_all_security_headers(client) -> None:
    resp = client.get("/api/notifications")
    assert resp.status_code == 200
    for header in _EXPECTED_HEADERS:
        assert header in resp.headers, f"missing {header}"


def test_security_header_values(client) -> None:
    h = client.get("/api/notifications").headers
    assert h["x-frame-options"] == "DENY"
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    assert "geolocation=()" in h["permissions-policy"]
    csp = h["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp


def test_csp_allows_same_origin_and_inline_ui(client) -> None:
    # Pragmatic policy must keep the existing HTMX + inline UI working.
    csp = client.get("/api/notifications").headers["content-security-policy"]
    assert "script-src 'self'" in csp  # vendored htmx.min.js
    assert "'unsafe-inline'" in csp  # inline style="" attributes
    assert "'unsafe-eval'" in csp  # htmx hx-on handlers


def test_headers_present_on_handled_error(client) -> None:
    # A 404 is produced by the exception middleware (below the header
    # middleware), so it still carries the security headers.
    resp = client.post("/api/notifications/999999/read")
    assert resp.status_code == 404
    for header in _EXPECTED_HEADERS:
        assert header in resp.headers


# --- CORS -------------------------------------------------------------------


def test_cross_origin_request_gets_no_acao_header(client) -> None:
    # allow_origins=[] -> no Access-Control-Allow-Origin is ever emitted, so a
    # browser refuses to expose the response to a cross-origin page.
    resp = client.get("/api/notifications", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


def test_no_wildcard_origin_anywhere(client) -> None:
    resp = client.get("/api/notifications", headers={"Origin": "http://evil.example"})
    assert resp.headers.get("access-control-allow-origin") != "*"


def test_preflight_is_not_granted(client) -> None:
    resp = client.options(
        "/api/notifications",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    # No permissive CORS response is produced for a cross-origin preflight.
    assert "access-control-allow-origin" not in resp.headers


# --- Generic 500 ------------------------------------------------------------


def test_unexpected_error_returns_generic_envelope(client) -> None:
    # Register a route that raises an unexpected error, then confirm the
    # catch-all handler returns the documented generic envelope (no leak).
    @client.app.get("/api/_boom_test")
    def _boom() -> dict:  # pragma: no cover - body never returns
        raise ValueError("internal detail that must not leak")

    safe_client = TestClient(client.app, raise_server_exceptions=False)
    resp = safe_client.get("/api/_boom_test")
    assert resp.status_code == 500
    assert resp.json() == {
        "status": "error",
        "message": "Internal server error",
        "error_code": "INTERNAL_ERROR",
    }
    # The underlying error message must not appear in the response.
    assert "internal detail" not in resp.text
