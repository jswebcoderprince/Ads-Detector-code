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


def _migration_001_detections_confidence(conn: sqlite3.Connection) -> None:
    """Add ``detections.confidence`` (see schema.py docstring for rationale).

    Guarded by a column check because a database created by a current build
    already has the column from ``SCHEMA_STATEMENTS``; only genuinely older
    databases need the ALTER.
    """
    if not _has_column(conn, "detections", "confidence"):
        conn.execute("ALTER TABLE detections ADD COLUMN confidence INTEGER;")


# (version, description, callable). Append only -- never renumber or edit an
# already-released migration, since databases in the field record versions
# by number.
MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "add detections.confidence", _migration_001_detections_confidence),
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
