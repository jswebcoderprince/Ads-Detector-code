"""Tests for database schema creation and integrity, per docs/TESTING.md
Section 9 ("Database Testing") and Section 11 ("Integration Testing")."""

from __future__ import annotations

import sqlite3

import pytest

from src.database.connection import Database
from src.database.schema import TABLE_NAMES


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "test_ads_detector.db"))
    database.initialize()
    return database


def test_initialize_creates_all_documented_tables(db: Database) -> None:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' " "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    table_names = {row["name"] for row in rows}
    for expected_table in TABLE_NAMES:
        assert expected_table in table_names


def test_initialize_is_idempotent(db: Database) -> None:
    # Calling initialize twice must not raise or duplicate tables.
    # 'schema_migrations' is migration bookkeeping (see migrations.py), not an
    # application table, so it is excluded from the count.
    db.initialize()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations'"
        ).fetchall()
    assert len(rows) == len(TABLE_NAMES)


def test_foreign_keys_are_enforced(db: Database) -> None:
    with db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO detections (website_id, platform, evidence) "
                "VALUES (9999, 'Google Ads', 'test evidence')"
            )
            conn.commit()


def test_websites_domain_is_unique(db: Database) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO websites (domain, url) VALUES ('example.com', NULL)")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO websites (domain, url) VALUES ('example.com', NULL)")
            conn.commit()
