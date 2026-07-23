"""Notification endpoints (Phase 5, Track A).

Read/manage application notifications. Notifications are created by internal
events (scan completion/failure), not by clients, so there is no POST-create
endpoint here. All responses use the standard ``{status, message, data}``
envelope; notification text is transported inside the JSON ``data`` field,
where JSON encoding neutralizes any markup (the HTMX layer additionally
escapes on render).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_db
from src.api.schemas import envelope
from src.database.connection import Database
from src.services.notifications import NotificationService

router = APIRouter(prefix="/api", tags=["notifications"])


@router.get("/notifications")
def list_notifications(db: Database = Depends(get_db)) -> dict:
    items = [n.to_dict() for n in NotificationService(db).list()]
    return envelope(items, "Notifications loaded")


@router.get("/notifications/unread-count")
def unread_count(db: Database = Depends(get_db)) -> dict:
    return envelope({"unread": NotificationService(db).unread_count()}, "Unread count loaded")


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: int, db: Database = Depends(get_db)) -> dict:
    service = NotificationService(db)
    updated = service.mark_read(notification_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Notification {notification_id} not found.")
    return envelope(updated.to_dict(), "Notification marked read")


@router.delete("/notifications/{notification_id}")
def delete_notification(notification_id: int, db: Database = Depends(get_db)) -> dict:
    from src.database.repository import NotificationRepository

    repo = NotificationRepository(db)
    if repo.get_by_id(notification_id) is None:
        raise HTTPException(status_code=404, detail=f"Notification {notification_id} not found.")
    repo.delete(notification_id)
    return envelope(None, "Notification deleted")
