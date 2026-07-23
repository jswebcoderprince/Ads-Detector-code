"""CRUD repositories for the Ads Detector database.

Per docs/CODING_STANDARDS.md, database access follows the repository
pattern rather than raw SQL scattered through business logic. Per
docs/ERROR_HANDLING.md, every method catches ``sqlite3.Error`` specifically
(never a bare ``except:``), logs the failure with context, and raises a
typed ``RepositoryError`` rather than leaking raw SQLite exceptions.

Covers the entities requested for the Database Layer:
    Website          -> WebsiteRepository
    Scan              -> ScanSessionRepository
    Detection         -> DetectionRepository (platform + evidence fields)
    Tag               -> TagRepository (includes website_tags association)
    Note              -> NoteRepository
    Export History    -> ExportRepository

"Technology" and "Evidence" are represented as fields on Detection, and
"Starred Website" is intentionally not implemented here -- see the note in
docs/DATABASE_DESIGN.md discrepancy raised during planning; it is not part
of the documented schema and belongs to FR-014 (Phase 3).
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from src.database.connection import Database
from src.database.models import (
    Detection,
    Export,
    Note,
    ScanQueueItem,
    ScanSession,
    Tag,
    Website,
)
from src.utils.logger import get_logger

logger = get_logger("database")


class RepositoryError(Exception):
    """Raised when a database operation fails. Wraps the underlying sqlite3.Error."""


def _handle(operation: str, table: str, exc: sqlite3.Error) -> None:
    logger.error(
        f"{operation} failed",
        extra={"context": {"table": table, "error": str(exc)}},
    )
    raise RepositoryError(f"Unable to {operation} on '{table}'. Please try again.") from exc


class WebsiteRepository:
    """CRUD operations for the ``websites`` table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, domain: str, url: Optional[str] = None) -> Website:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO websites (domain, url) VALUES (?, ?)",
                    (domain, url),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"Website with domain '{domain}' already exists.") from exc
        except sqlite3.Error as exc:
            _handle("create website", "websites", exc)

    def get_by_id(self, website_id: int) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM websites WHERE id = ?", (website_id,)
                ).fetchone()
                return Website.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read website", "websites", exc)

    def get_by_domain(self, domain: str) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM websites WHERE domain = ?", (domain,)
                ).fetchone()
                return Website.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read website", "websites", exc)

    def list_all(self, limit: int = 100, offset: int = 0) -> list[Website]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM websites ORDER BY id LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [Website.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list websites", "websites", exc)

    def update(self, website_id: int, url: Optional[str]) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE websites SET url = ? WHERE id = ?", (url, website_id)
                )
                conn.commit()
                return self.get_by_id(website_id)
        except sqlite3.Error as exc:
            _handle("update website", "websites", exc)

    def delete(self, website_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM websites WHERE id = ?", (website_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete website", "websites", exc)


class ScanSessionRepository:
    """CRUD operations for the ``scan_sessions`` table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, scan_name: str, total_domains: int = 0) -> ScanSession:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO scan_sessions (scan_name, total_domains, status) "
                    "VALUES (?, ?, 'pending')",
                    (scan_name, total_domains),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create scan session", "scan_sessions", exc)

    def get_by_id(self, scan_id: int) -> Optional[ScanSession]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM scan_sessions WHERE id = ?", (scan_id,)
                ).fetchone()
                return ScanSession.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read scan session", "scan_sessions", exc)

    def list_all(self, limit: int = 100, offset: int = 0) -> list[ScanSession]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM scan_sessions ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [ScanSession.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list scan sessions", "scan_sessions", exc)

    def update_status(
        self,
        scan_id: int,
        status: str,
        completed_domains: Optional[int] = None,
        failed_domains: Optional[int] = None,
    ) -> Optional[ScanSession]:
        try:
            with self._db.connect() as conn:
                fields = ["status = ?"]
                params: list[object] = [status]
                if completed_domains is not None:
                    fields.append("completed_domains = ?")
                    params.append(completed_domains)
                if failed_domains is not None:
                    fields.append("failed_domains = ?")
                    params.append(failed_domains)
                if status == "completed":
                    fields.append("completed_at = CURRENT_TIMESTAMP")
                params.append(scan_id)
                conn.execute(
                    f"UPDATE scan_sessions SET {', '.join(fields)} WHERE id = ?",
                    params,
                )
                conn.commit()
                return self.get_by_id(scan_id)
        except sqlite3.Error as exc:
            _handle("update scan session", "scan_sessions", exc)

    def delete(self, scan_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM scan_sessions WHERE id = ?", (scan_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete scan session", "scan_sessions", exc)


class ScanQueueRepository:
    """CRUD operations for the ``scan_queue`` table.

    Populated by the CSV Processing Engine's hand-off step
    (docs/CSV_PROCESSING_ENGINE.md Section 13, "Scan Queue Integration") --
    only clean, validated domains are ever inserted here.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, scan_id: int, website_id: int) -> ScanQueueItem:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO scan_queue (scan_id, website_id, status) "
                    "VALUES (?, ?, 'pending')",
                    (scan_id, website_id),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create scan queue item", "scan_queue", exc)

    def bulk_create(self, scan_id: int, website_ids: list[int]) -> int:
        """Insert many pending queue items in a single transaction.

        Returns the number of rows inserted.
        """
        try:
            with self._db.connect() as conn:
                conn.executemany(
                    "INSERT INTO scan_queue (scan_id, website_id, status) "
                    "VALUES (?, ?, 'pending')",
                    [(scan_id, website_id) for website_id in website_ids],
                )
                conn.commit()
                return len(website_ids)
        except sqlite3.Error as exc:
            _handle("bulk create scan queue items", "scan_queue", exc)

    def get_by_id(self, queue_item_id: int) -> Optional[ScanQueueItem]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM scan_queue WHERE id = ?", (queue_item_id,)
                ).fetchone()
                return ScanQueueItem.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read scan queue item", "scan_queue", exc)

    def list_by_scan(self, scan_id: int) -> list[ScanQueueItem]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM scan_queue WHERE scan_id = ? ORDER BY id",
                    (scan_id,),
                ).fetchall()
                return [ScanQueueItem.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list scan queue items", "scan_queue", exc)

    def update_status(self, queue_item_id: int, status: str) -> Optional[ScanQueueItem]:
        try:
            with self._db.connect() as conn:
                fields = ["status = ?"]
                params: list[object] = [status]
                if status == "processing":
                    fields.append("started_at = CURRENT_TIMESTAMP")
                elif status in ("completed", "failed"):
                    fields.append("completed_at = CURRENT_TIMESTAMP")
                params.append(queue_item_id)
                conn.execute(
                    f"UPDATE scan_queue SET {', '.join(fields)} WHERE id = ?",
                    params,
                )
                conn.commit()
                return self.get_by_id(queue_item_id)
        except sqlite3.Error as exc:
            _handle("update scan queue item", "scan_queue", exc)


class DetectionRepository:
    """CRUD operations for the ``detections`` table.

    Every detection must carry evidence, per docs/AI_IMPLEMENTATION_RULES.md
    Section 7 ("Every detection requires: Technology Name, Detection
    Pattern, Evidence, Confidence Score") -- ``create`` enforces this by
    requiring a non-empty ``evidence`` string.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, website_id: int, platform: str, evidence: str) -> Detection:
        if not evidence or not evidence.strip():
            raise RepositoryError(
                "Detection evidence is required and cannot be empty."
            )
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO detections (website_id, platform, evidence) "
                    "VALUES (?, ?, ?)",
                    (website_id, platform, evidence),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create detection", "detections", exc)

    def get_by_id(self, detection_id: int) -> Optional[Detection]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM detections WHERE id = ?", (detection_id,)
                ).fetchone()
                return Detection.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read detection", "detections", exc)

    def list_by_website(self, website_id: int) -> list[Detection]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM detections WHERE website_id = ? ORDER BY id",
                    (website_id,),
                ).fetchall()
                return [Detection.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list detections", "detections", exc)

    def delete(self, detection_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM detections WHERE id = ?", (detection_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete detection", "detections", exc)


class TagRepository:
    """CRUD operations for ``tags`` and the ``website_tags`` association table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, tag_name: str) -> Tag:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO tags (tag_name) VALUES (?)", (tag_name,)
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"Tag '{tag_name}' already exists.") from exc
        except sqlite3.Error as exc:
            _handle("create tag", "tags", exc)

    def get_by_id(self, tag_id: int) -> Optional[Tag]:
        try:
            with self._db.connect() as conn:
                row = conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()
                return Tag.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read tag", "tags", exc)

    def list_all(self) -> list[Tag]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute("SELECT * FROM tags ORDER BY tag_name").fetchall()
                return [Tag.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list tags", "tags", exc)

    def delete(self, tag_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM website_tags WHERE tag_id = ?", (tag_id,))
                conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete tag", "tags", exc)

    def assign_to_website(self, website_id: int, tag_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO website_tags (website_id, tag_id) "
                    "VALUES (?, ?)",
                    (website_id, tag_id),
                )
                conn.commit()
        except sqlite3.Error as exc:
            _handle("assign tag", "website_tags", exc)

    def remove_from_website(self, website_id: int, tag_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "DELETE FROM website_tags WHERE website_id = ? AND tag_id = ?",
                    (website_id, tag_id),
                )
                conn.commit()
        except sqlite3.Error as exc:
            _handle("remove tag", "website_tags", exc)

    def list_for_website(self, website_id: int) -> list[Tag]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT tags.* FROM tags
                    JOIN website_tags ON website_tags.tag_id = tags.id
                    WHERE website_tags.website_id = ?
                    ORDER BY tags.tag_name
                    """,
                    (website_id,),
                ).fetchall()
                return [Tag.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list tags for website", "website_tags", exc)


class NoteRepository:
    """CRUD operations for the ``notes`` table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, website_id: int, note_text: str) -> Note:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO notes (website_id, note_text) VALUES (?, ?)",
                    (website_id, note_text),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create note", "notes", exc)

    def get_by_id(self, note_id: int) -> Optional[Note]:
        try:
            with self._db.connect() as conn:
                row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
                return Note.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read note", "notes", exc)

    def list_by_website(self, website_id: int) -> list[Note]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM notes WHERE website_id = ? ORDER BY created_at DESC",
                    (website_id,),
                ).fetchall()
                return [Note.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list notes", "notes", exc)

    def update(self, note_id: int, note_text: str) -> Optional[Note]:
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE notes SET note_text = ?, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?",
                    (note_text, note_id),
                )
                conn.commit()
                return self.get_by_id(note_id)
        except sqlite3.Error as exc:
            _handle("update note", "notes", exc)

    def delete(self, note_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete note", "notes", exc)


class ExportRepository:
    """CRUD operations for the ``exports`` table (export history)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, file_name: str, export_type: str, record_count: int) -> Export:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO exports (file_name, export_type, record_count) "
                    "VALUES (?, ?, ?)",
                    (file_name, export_type, record_count),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create export record", "exports", exc)

    def get_by_id(self, export_id: int) -> Optional[Export]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM exports WHERE id = ?", (export_id,)
                ).fetchone()
                return Export.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read export record", "exports", exc)

    def list_all(self, limit: int = 100, offset: int = 0) -> list[Export]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM exports ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [Export.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list export records", "exports", exc)
