"""Operational endpoint tests (Phase 6 F2): health, ready, version."""

from __future__ import annotations

from src.version import __version__


def test_health_returns_ok_envelope(client) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "success",
        "message": "Service healthy",
        "data": {"status": "ok"},
    }


def test_ready_reports_database_ok(client) -> None:
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["data"] == {"database": "ok"}


def test_ready_returns_503_when_database_unavailable(client, monkeypatch) -> None:
    # Force the DB ping to fail -> readiness must report not-ready (503).
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(client.app.state.db, "connect", boom)
    resp = client.get("/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "error"
    assert body["error_code"] == "NOT_READY"


def test_version_returns_constant(client) -> None:
    resp = client.get("/version")
    assert resp.status_code == 200
    assert resp.json()["data"] == {"version": __version__}


def test_version_matches_fastapi_metadata(client) -> None:
    # Single source of truth: the FastAPI app version equals /version.
    assert client.app.version == __version__


def test_ops_endpoints_have_security_headers(client) -> None:
    # Ops endpoints go through the same middleware stack.
    for path in ("/health", "/version"):
        resp = client.get(path)
        assert resp.headers["x-frame-options"] == "DENY"
        assert "content-security-policy" in resp.headers
