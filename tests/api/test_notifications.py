"""API tests for notification endpoints (Phase 5, Track A)."""

from __future__ import annotations

from src.services.notifications import NotificationService


def _seed(db, n_success=1, n_error=0):
    svc = NotificationService(db)
    ids = []
    for i in range(n_success):
        ids.append(svc.notify_scan_completed(f"S{i}", completed=1, failed=0, total=1).id)
    for i in range(n_error):
        ids.append(svc.notify_scan_failed(f"E{i}", failed=1, total=1).id)
    return ids


def test_list_notifications_envelope(client, db) -> None:
    _seed(db, n_success=2)
    resp = client.get("/api/notifications")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["message"] == "Notifications loaded"
    assert len(body["data"]) == 2
    assert {"id", "title", "message", "type", "is_read", "created_at"} <= set(body["data"][0])


def test_unread_count_endpoint(client, db) -> None:
    _seed(db, n_success=2, n_error=1)
    resp = client.get("/api/notifications/unread-count")
    assert resp.status_code == 200
    assert resp.json()["data"] == {"unread": 3}


def test_mark_read_endpoint(client, db) -> None:
    ids = _seed(db, n_success=1)
    resp = client.post(f"/api/notifications/{ids[0]}/read")
    assert resp.status_code == 200
    assert resp.json()["data"]["is_read"] is True
    assert client.get("/api/notifications/unread-count").json()["data"]["unread"] == 0


def test_mark_read_missing_is_404(client) -> None:
    resp = client.post("/api/notifications/9999/read")
    assert resp.status_code == 404
    assert resp.json()["error_code"] == "NOT_FOUND"


def test_delete_endpoint(client, db) -> None:
    ids = _seed(db, n_success=1)
    resp = client.delete(f"/api/notifications/{ids[0]}")
    assert resp.status_code == 200
    assert resp.json()["message"] == "Notification deleted"
    assert client.get("/api/notifications").json()["data"] == []


def test_delete_missing_is_404(client) -> None:
    resp = client.delete("/api/notifications/9999")
    assert resp.status_code == 404


def test_notification_markup_escaped_on_wire(client, db) -> None:
    # A scan named with markup: the message must not carry a raw <script> on
    # the JSON wire (HTMLSafeJSONResponse escapes <, >, &).
    NotificationService(db).notify_scan_completed(
        "<script>alert(1)</script>", completed=1, failed=0, total=1
    )
    raw = client.get("/api/notifications").text
    assert "<script>alert(1)</script>" not in raw
    assert "\\u003cscript\\u003e" in raw
