"""Versioned schema migrations.

Per docs/AI_IMPLEMENTATION_RULES.md Section 5 ("Database Rules"): schema
changes must always be applied through migrations rather than by editing
tables in place, so that an existing ``ads_detector.db`` created by an older
build upgrades cleanly instead of failing at query time.

schema.py remains the definition of a *freshly created* database. This
module carries the same changes forward onto databases that already exist.
The two must stay in agreement: any column added to schema.py needs a
matching migration here.

Migrations are applied in ascending version order inside a single
transaction each, and every applied version is recorded in the
``schema_migrations`` table so re-running is a no-op.
"""

from __future__ import annotations

import sqlite3

from src.utils.logger import get_logger

logger = get_logger("database")


_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
    return any(row["name"] == column for row in rows)


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table,),
    ).fetchone()
    return row is not None


def _migration_001_detections_confidence(conn: sqlite3.Connection) -> None:
    """Add ``detections.confidence`` (see schema.py docstring for rationale).

    Guarded by a column check because a database created by a current build
    already has the column from ``SCHEMA_STATEMENTS``; only genuinely older
    databases need the ALTER.
    """
    if not _has_column(conn, "detections", "confidence"):
        conn.execute("ALTER TABLE detections ADD COLUMN confidence INTEGER;")


def _migration_002_detections_scan_id(conn: sqlite3.Connection) -> None:
    """Add ``detections.scan_id`` so detections can be attributed to a scan.

    Nullable: detection rows written before this migration have no scan to
    attribute to, and forcing a value would be inventing data. New rows
    always set it (see DetectionRepository.create). A column-add ALTER cannot
    declare an inline FOREIGN KEY in SQLite, so the scan_sessions reference is
    enforced at the application layer here; a fresh database created from
    SCHEMA_STATEMENTS does carry the declared FK.
    """
    if not _has_column(conn, "detections", "scan_id"):
        conn.execute("ALTER TABLE detections ADD COLUMN scan_id INTEGER;")


def _migration_003_scan_artifacts(conn: sqlite3.Connection) -> None:
    """Create the ``scan_artifacts`` table on databases created before it.

    Mirrors the definition in schema.py. Kept in sync by the paired test
    ``test_migrated_artifacts_table_matches_fresh_schema``.
    """
    if not _has_table(conn, "scan_artifacts"):
        conn.execute("""
            CREATE TABLE scan_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_id INTEGER NOT NULL,
                website_id INTEGER NOT NULL,
                final_url TEXT,
                status_code INTEGER,
                load_time_ms INTEGER,
                html BLOB,
                script_urls TEXT,
                inline_scripts TEXT,
                request_urls TEXT,
                cookie_names TEXT,
                response_headers TEXT,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (scan_id) REFERENCES scan_sessions (id),
                FOREIGN KEY (website_id) REFERENCES websites (id),
                UNIQUE (scan_id, website_id)
            );
            """)


def _migration_004_scan_results_error_and_duration(conn: sqlite3.Connection) -> None:
    """Add ``scan_results.error_message`` and ``scan_results.duration_ms``.

    FR-006 requires a failed scan to record why it failed and how long it
    took; both were absent from the original scan_results definition.
    """
    if not _has_column(conn, "scan_results", "error_message"):
        conn.execute("ALTER TABLE scan_results ADD COLUMN error_message TEXT;")
    if not _has_column(conn, "scan_results", "duration_ms"):
        conn.execute("ALTER TABLE scan_results ADD COLUMN duration_ms INTEGER;")


def _migration_005_websites_star(conn: sqlite3.Connection) -> None:
    """Add the FR-014 star / bookmark columns to ``websites``.

    ``is_starred`` defaults to 0 so every existing website is treated as not
    starred. ``starred_at`` is nullable and set only when a website is
    starred. See PHASE3_DECISIONS.md D-5 for why the flag lives on
    ``websites`` rather than a separate table.
    """
    if not _has_column(conn, "websites", "is_starred"):
        conn.execute(
            "ALTER TABLE websites ADD COLUMN is_starred BOOLEAN NOT NULL DEFAULT 0;"
        )
    if not _has_column(conn, "websites", "starred_at"):
        conn.execute("ALTER TABLE websites ADD COLUMN starred_at DATETIME;")


def _migration_006_scan_results_classification(conn: sqlite3.Connection) -> None:
    """Add ``scan_results.confidence_level`` and ``scan_results.classification``.

    FR-008 / FR-010 / FR-011 require a stored confidence label (High/Medium/
    Low) and a prospect classification (Hot/Warm/Cold) per result. Both are
    nullable TEXT; results scored before this migration simply have no label
    until the row is (re-)scored. See PHASE3_DECISIONS.md D-5.
    """
    if not _has_column(conn, "scan_results", "confidence_level"):
        conn.execute("ALTER TABLE scan_results ADD COLUMN confidence_level TEXT;")
    if not _has_column(conn, "scan_results", "classification"):
        conn.execute("ALTER TABLE scan_results ADD COLUMN classification TEXT;")


# (version, description, callable). Append only -- never renumber or edit an
# already-released migration, since databases in the field record versions
# by number.
MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "add detections.confidence", _migration_001_detections_confidence),
    (2, "add detections.scan_id", _migration_002_detections_scan_id),
    (3, "add scan_artifacts table", _migration_003_scan_artifacts),
    (
        4,
        "add scan_results.error_message and duration_ms",
        _migration_004_scan_results_error_and_duration,
    ),
    (5, "add websites.is_starred and starred_at", _migration_005_websites_star),
    (
        6,
        "add scan_results.confidence_level and classification",
        _migration_006_scan_results_classification,
    ),
]


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """Apply every migration not yet recorded against this database.

    Returns the versions applied during this call (empty if already current).
    """
    conn.execute(_MIGRATIONS_TABLE)

    applied_rows = conn.execute("SELECT version FROM schema_migrations;").fetchall()
    already_applied = {row["version"] for row in applied_rows}

    newly_applied: list[int] = []
    for version, description, migrate in sorted(MIGRATIONS, key=lambda item: item[0]):
        if version in already_applied:
            continue

        migrate(conn)  # type: ignore[operator]
        conn.execute("INSERT INTO schema_migrations (version) VALUES (?);", (version,))
        newly_applied.append(version)

        logger.info(
            "schema migration applied",
            extra={"context": {"version": version, "description": description}},
        )

    return newly_applied
