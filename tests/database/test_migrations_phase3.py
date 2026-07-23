"""Migration tests for the Phase 3 schema changes (migrations 005-006).

Required before the migrations are considered done (PHASE3_DECISIONS.md D-6).
Covers the two starting states a migration must handle and proves rollback
safety:

  1. An empty database (fresh install) initializes fully.
  2. A latest-Phase-2 database upgrades additively, preserving data.
  3. A failed migration leaves the database completely unchanged (atomic).
  4. Migrations are idempotent (never re-applied).
  5. A freshly-created schema and a migrated legacy schema are identical.

Migration 005: websites.is_starred, websites.starred_at
Migration 006: scan_results.confidence_level, scan_results.classification
"""

from __future__ import annotations

import sqlite3

import pytest

from src.database import migrations as migrations_module
from src.database.connection import Database, DatabaseConnectionError
from src.database.migrations import apply_migrations


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _versions(conn: sqlite3.Connection) -> set[int]:
    return {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}


def _build_phase2_database(path: str) -> None:
    """Create a database at the exact schema state shipped for Phase 2.

    That is: migrations 1-4 recorded, with the Phase 2 column set but WITHOUT
    the Phase 3 columns (websites.is_starred/starred_at,
    scan_results.confidence_level/classification).
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO schema_migrations (version) VALUES (1), (2), (3), (4);

        CREATE TABLE scan_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_name TEXT NOT NULL,
            total_domains INTEGER NOT NULL DEFAULT 0,
            completed_domains INTEGER NOT NULL DEFAULT 0,
            failed_domains INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at DATETIME
        );

        CREATE TABLE websites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL UNIQUE,
            url TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE scan_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            website_id INTEGER NOT NULL,
            scan_id INTEGER NOT NULL,
            ads_detected BOOLEAN NOT NULL DEFAULT 0,
            confidence_score INTEGER,
            prospect_score INTEGER,
            error_message TEXT,
            duration_ms INTEGER,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    # Seed data whose survival across the migration we will assert.
    conn.execute("INSERT INTO scan_sessions (scan_name) VALUES ('Legacy Scan');")
    conn.execute("INSERT INTO websites (domain, url) VALUES ('legacy.com', 'https://legacy.com');")
    conn.execute(
        "INSERT INTO scan_results (website_id, scan_id, ads_detected, confidence_score) "
        "VALUES (1, 1, 1, 92);"
    )
    conn.commit()
    conn.close()


# --- 1. Empty database ------------------------------------------------------


def test_empty_database_initializes_with_all_migrations(tmp_path) -> None:
    path = str(tmp_path / "empty.db")
    Database(database_path=path).initialize()

    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        assert {1, 2, 3, 4, 5, 6} <= _versions(conn)
        assert {"is_starred", "starred_at"} <= _columns(conn, "websites")
        assert {"confidence_level", "classification"} <= _columns(conn, "scan_results")


# --- 2. Latest Phase 2 database ---------------------------------------------


def test_latest_phase2_database_upgrades_additively(tmp_path) -> None:
    path = str(tmp_path / "phase2.db")
    _build_phase2_database(path)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    applied = apply_migrations(conn)
    conn.commit()

    # Only the two new migrations run; 1-4 were already recorded.
    assert applied == [5, 6]
    assert {"is_starred", "starred_at"} <= _columns(conn, "websites")
    assert {"confidence_level", "classification"} <= _columns(conn, "scan_results")

    # Existing data is preserved, and the new star flag defaults to not-starred.
    website = conn.execute("SELECT * FROM websites WHERE domain = 'legacy.com'").fetchone()
    assert website is not None
    assert bool(website["is_starred"]) is False
    assert website["starred_at"] is None

    result = conn.execute("SELECT * FROM scan_results WHERE website_id = 1").fetchone()
    assert result["confidence_score"] == 92  # untouched
    assert result["confidence_level"] is None  # new column, unset
    assert result["classification"] is None
    conn.close()


def test_phase2_database_fully_initializes_through_connection(tmp_path) -> None:
    """The real init path (schema + migrations + indexes) on a Phase 2 DB."""
    path = str(tmp_path / "phase2_full.db")
    _build_phase2_database(path)

    Database(database_path=path).initialize()  # must not raise

    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        assert {1, 2, 3, 4, 5, 6} <= _versions(conn)
        assert {"is_starred", "starred_at"} <= _columns(conn, "websites")
        # Original row survived the full upgrade.
        assert conn.execute("SELECT COUNT(*) AS n FROM websites").fetchone()["n"] == 1


# --- 3. Rollback safety -----------------------------------------------------


def test_failed_migration_rolls_back_atomically(tmp_path, monkeypatch) -> None:
    """If a later migration fails, an earlier one in the same run is undone.

    Proves the whole initialize() is atomic: nothing is committed unless every
    migration succeeds, and the failed version is never recorded.
    """
    path = str(tmp_path / "rollback.db")
    _build_phase2_database(path)  # has versions 1-4, no Phase 3 columns

    def _bad_migration(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE table_that_does_not_exist ADD COLUMN x TEXT;")

    # Real 005 (succeeds) followed by a broken 006 (raises).
    good_005 = migrations_module.MIGRATIONS[4]
    monkeypatch.setattr(
        migrations_module,
        "MIGRATIONS",
        [
            migrations_module.MIGRATIONS[0],
            migrations_module.MIGRATIONS[1],
            migrations_module.MIGRATIONS[2],
            migrations_module.MIGRATIONS[3],
            good_005,
            (6, "deliberately failing migration", _bad_migration),
        ],
    )

    with pytest.raises(DatabaseConnectionError):
        Database(database_path=path).initialize()

    # Verify the database is exactly as it was: no version 5 or 6 recorded,
    # and migration 005's column change was rolled back with 006's failure.
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        assert _versions(conn) == {1, 2, 3, 4}
        assert "is_starred" not in _columns(conn, "websites")
        assert conn.execute("SELECT COUNT(*) AS n FROM websites").fetchone()["n"] == 1


# --- 4. Idempotency ---------------------------------------------------------


def test_migrations_not_reapplied(tmp_path) -> None:
    path = str(tmp_path / "idempotent.db")
    database = Database(database_path=path)
    database.initialize()

    with database.connect() as conn:
        second_run = apply_migrations(conn)
    assert second_run == []


def test_initialize_twice_is_stable(tmp_path) -> None:
    path = str(tmp_path / "twice.db")
    Database(database_path=path).initialize()
    Database(database_path=path).initialize()  # must not raise

    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        versions = [row["version"] for row in conn.execute("SELECT version FROM schema_migrations")]
    assert versions == sorted(set(versions))  # no duplicates


# --- 5. Fresh / migrated parity ---------------------------------------------


def test_fresh_and_migrated_schemas_match(tmp_path) -> None:
    """A migrated Phase 2 DB must be schema-identical to a fresh one."""
    fresh = str(tmp_path / "fresh.db")
    Database(database_path=fresh).initialize()

    migrated = str(tmp_path / "migrated.db")
    _build_phase2_database(migrated)
    Database(database_path=migrated).initialize()

    with sqlite3.connect(fresh) as fc, sqlite3.connect(migrated) as mc:
        fc.row_factory = mc.row_factory = sqlite3.Row
        for table in ("websites", "scan_results"):
            assert _columns(fc, table) == _columns(mc, table), f"mismatch in {table}"
