"""CRUD repositories for the Ads Detector database.

Per docs/CODING_STANDARDS.md, database access follows the repository
pattern rather than raw SQL scattered through business logic. Per
docs/ERROR_HANDLING.md, every method catches ``sqlite3.Error`` specifically
(never a bare ``except:``), logs the failure with context, and raises a
typed ``RepositoryError`` rather than leaking raw SQLite exceptions.

Covers the entities requested for the Database Layer:
    Website          -> WebsiteRepository
    Scan              -> ScanSessionRepository
    Scan Queue        -> ScanQueueRepository
    Detection         -> DetectionRepository (platform + evidence fields)
    Scan Result       -> ScanResultRepository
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
import json
import zlib

from src.database.models import (
    Detection,
    Export,
    Note,
    Notification,
    ScanArtifact,
    ScanQueueItem,
    ScanResult,
    ScanSession,
    Setting,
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


def _like_escape(term: str) -> str:
    """Escape LIKE wildcards so user input matches literally (with ESCAPE '\\')."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
                row = conn.execute("SELECT * FROM websites WHERE id = ?", (website_id,)).fetchone()
                return Website.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read website", "websites", exc)

    def get_by_domain(self, domain: str) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                row = conn.execute("SELECT * FROM websites WHERE domain = ?", (domain,)).fetchone()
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

    def search(self, term: str, limit: int = 20) -> list[Website]:
        """Websites whose domain contains ``term`` (case-insensitive).

        Used by the dashboard quick search. The term is bound as a parameter
        (LIKE) -- never interpolated -- so it is injection-safe. An empty term
        returns nothing rather than the whole table.
        """
        cleaned = term.strip()
        if not cleaned:
            return []
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM websites WHERE domain LIKE ? ESCAPE '\\' "
                    "ORDER BY domain LIMIT ?",
                    (f"%{_like_escape(cleaned)}%", limit),
                ).fetchall()
                return [Website.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("search websites", "websites", exc)

    def update(self, website_id: int, url: Optional[str]) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                conn.execute("UPDATE websites SET url = ? WHERE id = ?", (url, website_id))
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

    def list_pending_by_scan(
        self, scan_id: int, limit: int, offset: int = 0
    ) -> list[ScanQueueItem]:
        """A page of still-pending queue items for a scan.

        Paginated so the queue runner never materializes an entire
        100,000-row queue in memory before scanning starts
        (DATABASE_DESIGN.md Section 14; FR-005 "Prevent memory overflow").
        """
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM scan_queue WHERE scan_id = ? AND status = 'pending' "
                    "ORDER BY id LIMIT ? OFFSET ?",
                    (scan_id, limit, offset),
                ).fetchall()
                return [ScanQueueItem.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list pending scan queue items", "scan_queue", exc)

    def reclaim_processing(self, scan_id: int) -> int:
        """Reset items stuck in 'processing' back to 'pending'; return count.

        An interrupted run (crash, kill, power loss) leaves items marked
        'processing' that no longer have a worker. Without this they are never
        picked up again, since the runner only processes 'pending' items --
        the domain would be silently dropped from the scan forever.

        Safe for this single-process application: there is never a live worker
        holding a 'processing' item at the moment a new run starts. A future
        multi-worker design must revisit this with a lease/timestamp guard so
        it cannot reclaim an item another worker is actively scanning.
        """
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "UPDATE scan_queue SET status = 'pending', started_at = NULL "
                    "WHERE scan_id = ? AND status = 'processing'",
                    (scan_id,),
                )
                conn.commit()
                return cursor.rowcount
        except sqlite3.Error as exc:
            _handle("reclaim processing scan queue items", "scan_queue", exc)

    def count_by_status(self, scan_id: int) -> dict[str, int]:
        """Count queue items per status for a scan.

        The scan session's progress counters are derived from this rather
        than from a per-run in-memory tally, so they stay correct across
        interruptions and resumes (FR-005 AC-006, "Progress updates
        correctly"). An in-memory tally starts from zero on each resumed run
        and therefore undercounts work done by earlier runs.
        """
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS n FROM scan_queue "
                    "WHERE scan_id = ? GROUP BY status",
                    (scan_id,),
                ).fetchall()
                return {row["status"]: row["n"] for row in rows}
        except sqlite3.Error as exc:
            _handle("count scan queue items by status", "scan_queue", exc)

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

    def create(
        self,
        website_id: int,
        platform: str,
        evidence: str,
        confidence: Optional[int] = None,
        scan_id: Optional[int] = None,
    ) -> Detection:
        if not evidence or not evidence.strip():
            raise RepositoryError("Detection evidence is required and cannot be empty.")
        if confidence is not None and not 1 <= confidence <= 100:
            # docs/CONFIDENCE_SCORING.md: "Every detected technology must be
            # assigned a confidence score between 1 and 100." A stored 0 would
            # mean "no detection", which must not exist as a row at all.
            raise RepositoryError(
                f"Detection confidence must be between 1 and 100, got: {confidence}"
            )
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO detections "
                    "(website_id, scan_id, platform, evidence, confidence) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (website_id, scan_id, platform, evidence, confidence),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create detection", "detections", exc)

    def delete_by_website_and_scan(self, website_id: int, scan_id: int) -> int:
        """Remove a website's detections for one specific scan only.

        Scoped to a single ``scan_id`` on purpose: a re-scan writes a new
        scan's rows and must not disturb the history of earlier scans
        (that history is what FR-016 compares). This is called before
        persisting a scan's detections so that re-persisting the *same* scan
        -- e.g. after a reclaimed, reprocessed queue item -- stays idempotent
        rather than duplicating rows.

        docs/CONFIDENCE_SCORING.md ("scores are not carried over from previous
        scans") is satisfied by reading each scan's own rows, not by deleting
        other scans' rows.
        """
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "DELETE FROM detections WHERE website_id = ? AND scan_id = ?",
                    (website_id, scan_id),
                )
                conn.commit()
                return cursor.rowcount
        except sqlite3.Error as exc:
            _handle("delete detections by website and scan", "detections", exc)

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
        """All detections for a website across every scan, oldest first."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM detections WHERE website_id = ? ORDER BY id",
                    (website_id,),
                ).fetchall()
                return [Detection.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list detections", "detections", exc)

    def list_by_website_and_scan(self, website_id: int, scan_id: int) -> list[Detection]:
        """Detections for a website in one specific scan (FR-016 history)."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM detections WHERE website_id = ? AND scan_id = ? ORDER BY id",
                    (website_id, scan_id),
                ).fetchall()
                return [Detection.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list detections by scan", "detections", exc)

    def count_by_scan(self, scan_id: int) -> int:
        """Total detections recorded for a scan (for progress summaries)."""
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM detections WHERE scan_id = ?",
                    (scan_id,),
                ).fetchone()
                return int(row["n"])
        except sqlite3.Error as exc:
            _handle("count detections by scan", "detections", exc)

    def delete(self, detection_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM detections WHERE id = ?", (detection_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete detection", "detections", exc)


class ScanResultRepository:
    """CRUD operations for the ``scan_results`` table.

    One row per (website, scan) pair, holding the rolled-up outcome of a
    scan: whether any advertising technology was found and the highest
    confidence achieved across that website's detections.

    ``prospect_score`` is deliberately left unset in this phase.
    docs/KNOWN_LIMITATIONS.md Section 13 ("No Built-in Lead Qualification")
    states the initial version does not determine business value or buying
    intent, so nothing here is qualified to populate it.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(
        self,
        website_id: int,
        scan_id: int,
        ads_detected: bool,
        confidence_score: Optional[int] = None,
        prospect_score: Optional[int] = None,
        error_message: Optional[str] = None,
        duration_ms: Optional[int] = None,
        confidence_level: Optional[str] = None,
        classification: Optional[str] = None,
    ) -> ScanResult:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO scan_results "
                    "(website_id, scan_id, ads_detected, confidence_score, "
                    "confidence_level, prospect_score, classification, "
                    "error_message, duration_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        website_id,
                        scan_id,
                        int(ads_detected),
                        confidence_score,
                        confidence_level,
                        prospect_score,
                        classification,
                        error_message,
                        duration_ms,
                    ),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create scan result", "scan_results", exc)

    def get_by_id(self, result_id: int) -> Optional[ScanResult]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM scan_results WHERE id = ?", (result_id,)
                ).fetchone()
                return ScanResult.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read scan result", "scan_results", exc)

    def update_scores(
        self,
        result_id: int,
        confidence_score: Optional[int],
        confidence_level: Optional[str],
        prospect_score: Optional[int],
        classification: Optional[str],
    ) -> Optional[ScanResult]:
        """Update the derived score fields of an existing result in place.

        Used by backfill scoring (re-derive scores from stored artifacts
        without re-scanning); the raw ``ads_detected`` / timing fields are
        left untouched.
        """
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE scan_results SET confidence_score = ?, "
                    "confidence_level = ?, prospect_score = ?, classification = ? "
                    "WHERE id = ?",
                    (confidence_score, confidence_level, prospect_score, classification, result_id),
                )
                conn.commit()
                return self.get_by_id(result_id)
        except sqlite3.Error as exc:
            _handle("update scan result scores", "scan_results", exc)

    def get_for_website_in_scan(self, website_id: int, scan_id: int) -> Optional[ScanResult]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM scan_results WHERE website_id = ? AND scan_id = ?",
                    (website_id, scan_id),
                ).fetchone()
                return ScanResult.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read scan result", "scan_results", exc)

    def list_by_scan(self, scan_id: int, limit: int = 100, offset: int = 0) -> list[ScanResult]:
        """Paginated results for one scan.

        Pagination is mandatory rather than optional here: DATABASE_DESIGN.md
        Section 14 requires the system to stay responsive across 100,000+
        websites, so no caller is given an unbounded fetch.
        """
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM scan_results WHERE scan_id = ? "
                    "ORDER BY confidence_score DESC, id LIMIT ? OFFSET ?",
                    (scan_id, limit, offset),
                ).fetchall()
                return [ScanResult.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list scan results", "scan_results", exc)

    def list_by_website(self, website_id: int) -> list[ScanResult]:
        """All results for one website across every scan, oldest first."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM scan_results WHERE website_id = ? ORDER BY id",
                    (website_id,),
                ).fetchall()
                return [ScanResult.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list scan results by website", "scan_results", exc)

    def count_with_ads(self, scan_id: int) -> int:
        """Websites in a scan where advertising technology was detected.

        Derived from the database (not an in-run tally) so the figure is
        correct even for a scan completed across several resumed runs.
        """
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM scan_results "
                    "WHERE scan_id = ? AND ads_detected = 1",
                    (scan_id,),
                ).fetchone()
                return int(row["n"])
        except sqlite3.Error as exc:
            _handle("count scan results with ads", "scan_results", exc)

    def delete(self, result_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM scan_results WHERE id = ?", (result_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete scan result", "scan_results", exc)


class ScanArtifactRepository:
    """Stores and retrieves raw captured scan signals (FR-006 Technical Data).

    Storage format (see docs/DATABASE_DESIGN.md schema additions):
      - ``html`` is zlib-compressed and held as a BLOB. Rendered pages are the
        single largest thing captured; compression typically cuts them by an
        order of magnitude, and the payload is never queried by content so it
        does not need to be stored as searchable text.
      - the list/dict fields are stored as JSON text.

    Callers pass and receive a plain ``ScanArtifact`` with a decompressed
    ``html`` string and native lists/dicts; the (de)compression and
    (de)serialization are entirely internal to this repository.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _compress(html: str) -> bytes:
        return zlib.compress(html.encode("utf-8"))

    @staticmethod
    def _decompress(blob: Optional[bytes]) -> str:
        if not blob:
            return ""
        return zlib.decompress(blob).decode("utf-8")

    def upsert(self, artifact: ScanArtifact) -> ScanArtifact:
        """Insert or replace the artifacts for one (scan, website) pair.

        Upsert rather than insert so that a reprocessed queue item (e.g. after
        a reclaimed 'processing' row) overwrites its prior artifacts instead
        of violating the UNIQUE(scan_id, website_id) constraint.
        """
        try:
            with self._db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO scan_artifacts
                        (scan_id, website_id, final_url, status_code, load_time_ms,
                         html, script_urls, inline_scripts, request_urls,
                         cookie_names, response_headers)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(scan_id, website_id) DO UPDATE SET
                        final_url = excluded.final_url,
                        status_code = excluded.status_code,
                        load_time_ms = excluded.load_time_ms,
                        html = excluded.html,
                        script_urls = excluded.script_urls,
                        inline_scripts = excluded.inline_scripts,
                        request_urls = excluded.request_urls,
                        cookie_names = excluded.cookie_names,
                        response_headers = excluded.response_headers
                    """,
                    (
                        artifact.scan_id,
                        artifact.website_id,
                        artifact.final_url,
                        artifact.status_code,
                        artifact.load_time_ms,
                        self._compress(artifact.html),
                        json.dumps(artifact.script_urls),
                        json.dumps(artifact.inline_scripts),
                        json.dumps(artifact.request_urls),
                        json.dumps(artifact.cookie_names),
                        json.dumps(artifact.response_headers),
                    ),
                )
                conn.commit()
        except sqlite3.Error as exc:
            _handle("store scan artifacts", "scan_artifacts", exc)

        stored = self.get_for_website_in_scan(artifact.scan_id, artifact.website_id)
        assert stored is not None  # just written
        return stored

    def get_for_website_in_scan(self, scan_id: int, website_id: int) -> Optional[ScanArtifact]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM scan_artifacts WHERE scan_id = ? AND website_id = ?",
                    (scan_id, website_id),
                ).fetchone()
                return self._from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read scan artifacts", "scan_artifacts", exc)

    def website_ids_for_scan(self, scan_id: int) -> list[int]:
        """Website ids that have stored artifacts for a scan (for backfill)."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT website_id FROM scan_artifacts WHERE scan_id = ? ORDER BY website_id",
                    (scan_id,),
                ).fetchall()
                return [row["website_id"] for row in rows]
        except sqlite3.Error as exc:
            _handle("list scan artifact website ids", "scan_artifacts", exc)

    def _from_row(self, row: sqlite3.Row) -> ScanArtifact:
        return ScanArtifact(
            id=row["id"],
            scan_id=row["scan_id"],
            website_id=row["website_id"],
            final_url=row["final_url"],
            status_code=row["status_code"],
            load_time_ms=row["load_time_ms"],
            html=self._decompress(row["html"]),
            script_urls=json.loads(row["script_urls"] or "[]"),
            inline_scripts=json.loads(row["inline_scripts"] or "[]"),
            request_urls=json.loads(row["request_urls"] or "[]"),
            cookie_names=json.loads(row["cookie_names"] or "[]"),
            response_headers=json.loads(row["response_headers"] or "{}"),
            created_at=row["created_at"],
        )


class StarRepository:
    """Star / bookmark operations on the ``websites`` table (FR-014).

    The star flag lives on ``websites`` (columns ``is_starred`` /
    ``starred_at``) rather than a separate table, per PHASE3_DECISIONS.md D-5.
    Starring is idempotent: starring an already-starred website is a no-op
    that leaves the original ``starred_at`` untouched, and likewise for
    unstarring.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def star(self, website_id: int) -> Website:
        """Mark a website as starred; set ``starred_at`` if newly starred."""
        return self._set_star(website_id, starred=True)

    def unstar(self, website_id: int) -> Website:
        """Remove a website's star and clear ``starred_at``."""
        return self._set_star(website_id, starred=False)

    def _set_star(self, website_id: int, starred: bool) -> Website:
        existing = self._get(website_id)
        if existing is None:
            raise RepositoryError(f"Website {website_id} does not exist.")
        try:
            with self._db.connect() as conn:
                if starred:
                    # Preserve the original starred_at if already starred.
                    conn.execute(
                        "UPDATE websites SET is_starred = 1, "
                        "starred_at = COALESCE(starred_at, CURRENT_TIMESTAMP) "
                        "WHERE id = ?",
                        (website_id,),
                    )
                else:
                    conn.execute(
                        "UPDATE websites SET is_starred = 0, starred_at = NULL WHERE id = ?",
                        (website_id,),
                    )
                conn.commit()
        except sqlite3.Error as exc:
            _handle("update star status", "websites", exc)
        return self._get(website_id)  # type: ignore[return-value]

    def is_starred(self, website_id: int) -> bool:
        website = self._get(website_id)
        return bool(website.is_starred) if website else False

    def list_starred(self, limit: int = 100, offset: int = 0) -> list[Website]:
        """Starred websites, most recently starred first (paginated)."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM websites WHERE is_starred = 1 "
                    "ORDER BY starred_at DESC, id LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [Website.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list starred websites", "websites", exc)

    def count_starred(self) -> int:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM websites WHERE is_starred = 1"
                ).fetchone()
                return int(row["n"])
        except sqlite3.Error as exc:
            _handle("count starred websites", "websites", exc)

    def _get(self, website_id: int) -> Optional[Website]:
        try:
            with self._db.connect() as conn:
                row = conn.execute("SELECT * FROM websites WHERE id = ?", (website_id,)).fetchone()
                return Website.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read website", "websites", exc)


class TagRepository:
    """CRUD operations for ``tags`` and the ``website_tags`` association table."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, tag_name: str) -> Tag:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute("INSERT INTO tags (tag_name) VALUES (?)", (tag_name,))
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

    def get_by_name(self, tag_name: str) -> Optional[Tag]:
        try:
            with self._db.connect() as conn:
                row = conn.execute("SELECT * FROM tags WHERE tag_name = ?", (tag_name,)).fetchone()
                return Tag.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read tag", "tags", exc)

    def get_or_create(self, tag_name: str) -> Tag:
        """Return an existing tag by name, creating it if absent (for the UI)."""
        existing = self.get_by_name(tag_name)
        return existing if existing is not None else self.create(tag_name)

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
                    "INSERT OR IGNORE INTO website_tags (website_id, tag_id) " "VALUES (?, ?)",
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
                row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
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


class NotificationRepository:
    """CRUD operations for the ``notifications`` table (Phase 5, Track A).

    Wires the previously-unused ``notifications`` table (present in the base
    schema since Phase 1). Mirrors the other repositories: bound parameters
    only, ``_handle`` for error wrapping, and ``from_row`` for row mapping.
    Notifications are application-wide (not scoped to a website or scan), so
    ``list_all`` returns them newest-first for the global bell/inbox.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, title: str, message: str, type: str) -> Notification:
        try:
            with self._db.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO notifications (title, message, type) VALUES (?, ?, ?)",
                    (title, message, type),
                )
                conn.commit()
                return self.get_by_id(cursor.lastrowid)  # type: ignore[arg-type]
        except sqlite3.Error as exc:
            _handle("create notification", "notifications", exc)

    def get_by_id(self, notification_id: int) -> Optional[Notification]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT * FROM notifications WHERE id = ?", (notification_id,)
                ).fetchone()
                return Notification.from_row(row) if row else None
        except sqlite3.Error as exc:
            _handle("read notification", "notifications", exc)

    def list_all(self, limit: int = 100, offset: int = 0) -> list[Notification]:
        try:
            with self._db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM notifications ORDER BY created_at DESC, id DESC "
                    "LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [Notification.from_row(row) for row in rows]
        except sqlite3.Error as exc:
            _handle("list notifications", "notifications", exc)

    def unread_count(self) -> int:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM notifications WHERE is_read = 0"
                ).fetchone()
                return int(row["n"])
        except sqlite3.Error as exc:
            _handle("count unread notifications", "notifications", exc)

    def mark_read(self, notification_id: int) -> Optional[Notification]:
        """Mark one notification read (idempotent); returns the updated row."""
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "UPDATE notifications SET is_read = 1 WHERE id = ?",
                    (notification_id,),
                )
                conn.commit()
                return self.get_by_id(notification_id)
        except sqlite3.Error as exc:
            _handle("mark notification read", "notifications", exc)

    def delete(self, notification_id: int) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete notification", "notifications", exc)


class SettingRepository:
    """Key/value store over the ``settings`` table (FR-017).

    Wires the previously-unused ``settings`` table. Values are stored as text
    (``setting_value``); the settings service is responsible for typing and
    validation. ``set`` is an upsert keyed on the unique ``setting_name``.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, name: str) -> Optional[str]:
        try:
            with self._db.connect() as conn:
                row = conn.execute(
                    "SELECT setting_value FROM settings WHERE setting_name = ?", (name,)
                ).fetchone()
                return row["setting_value"] if row else None
        except sqlite3.Error as exc:
            _handle("read setting", "settings", exc)

    def set(self, name: str, value: str) -> Setting:
        """Insert or update a setting, refreshing ``updated_at``."""
        try:
            with self._db.connect() as conn:
                conn.execute(
                    "INSERT INTO settings (setting_name, setting_value) VALUES (?, ?) "
                    "ON CONFLICT(setting_name) DO UPDATE SET "
                    "setting_value = excluded.setting_value, updated_at = CURRENT_TIMESTAMP",
                    (name, value),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM settings WHERE setting_name = ?", (name,)
                ).fetchone()
                return Setting.from_row(row)
        except sqlite3.Error as exc:
            _handle("write setting", "settings", exc)

    def all(self) -> dict[str, str]:
        """All stored settings as a name->value dict."""
        try:
            with self._db.connect() as conn:
                rows = conn.execute("SELECT setting_name, setting_value FROM settings").fetchall()
                return {row["setting_name"]: row["setting_value"] for row in rows}
        except sqlite3.Error as exc:
            _handle("list settings", "settings", exc)

    def delete(self, name: str) -> None:
        try:
            with self._db.connect() as conn:
                conn.execute("DELETE FROM settings WHERE setting_name = ?", (name,))
                conn.commit()
        except sqlite3.Error as exc:
            _handle("delete setting", "settings", exc)
