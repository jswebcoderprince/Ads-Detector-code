"""Notification service (Phase 5, Track A).

Turns application events into stored notifications and exposes the read-side
the UI needs (list, unread count, mark-read). Business rules live here; the
``NotificationRepository`` only persists.

Scope for Track A is deliberately narrow: only scan completion and scan
failure produce notifications. Export, backup, and settings events do not.

The service takes plain primitives (never the scanner's summary type), so it
carries no dependency on the scanner package -- the caller extracts the counts
it needs. This keeps the layering one-directional (scanner/api -> services ->
database).
"""

from __future__ import annotations

from typing import Optional

from src.database.connection import Database
from src.database.models import Notification
from src.database.repository import NotificationRepository

# Semantic notification types (also used by the UI to pick a badge style).
TYPE_SUCCESS = "success"
TYPE_ERROR = "error"


class NotificationService:
    def __init__(self, db: Database) -> None:
        self._repo = NotificationRepository(db)

    # --- creation (scan events only, per Track A scope) ---------------------

    def notify_scan_completed(
        self, scan_name: str, *, completed: int, failed: int, total: int
    ) -> Notification:
        """Record a 'scan completed' notification (success)."""
        detail = f"{completed}/{total} domains scanned"
        if failed:
            detail += f", {failed} failed"
        return self._repo.create("Scan completed", f"'{scan_name}' — {detail}.", TYPE_SUCCESS)

    def notify_scan_failed(self, scan_name: str, *, failed: int, total: int) -> Notification:
        """Record a 'scan failed' notification (error)."""
        message = f"'{scan_name}' — {failed}/{total} domains could not be scanned."
        return self._repo.create("Scan failed", message, TYPE_ERROR)

    def notify_scan_finished(
        self, scan_name: str, *, completed: int, failed: int, total: int
    ) -> Notification:
        """Emit the right notification for a finished scan.

        A scan is treated as *failed* only when work was attempted but nothing
        completed (``completed == 0`` with failures). Otherwise it is a
        completion, even if some individual domains failed -- mirroring the
        dashboard's scan-state logic.
        """
        if total > 0 and completed == 0 and failed > 0:
            return self.notify_scan_failed(scan_name, failed=failed, total=total)
        return self.notify_scan_completed(
            scan_name, completed=completed, failed=failed, total=total
        )

    # --- read side ----------------------------------------------------------

    def list(self, limit: int = 50) -> list[Notification]:
        return self._repo.list_all(limit=limit)

    def unread_count(self) -> int:
        return self._repo.unread_count()

    def mark_read(self, notification_id: int) -> Optional[Notification]:
        return self._repo.mark_read(notification_id)

    def delete(self, notification_id: int) -> None:
        self._repo.delete(notification_id)
