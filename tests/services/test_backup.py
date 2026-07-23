"""Tests for the database backup service (FR-009 AC-006).

Written before the implementation. Backup uses SQLite ``VACUUM INTO`` for a
consistent snapshot, must validate the destination, must never silently
overwrite an existing backup, must fail safely, and must not affect the source
database's integrity.
"""

from __future__ import annotations

import sqlite3

import pytest

from src.database.connection import Database
from src.database.repository import WebsiteRepository
from src.services.backup import BackupError, BackupService


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "app.db"))
    database.initialize()
    # Seed a row so we can verify the backup actually contains the data.
    WebsiteRepository(database).create(domain="example.com")
    return database


def _service(db, backup_dir) -> BackupService:
    return BackupService(db.database_path, str(backup_dir))


# --- Successful backup ------------------------------------------------------


def test_backup_creates_a_file(db, tmp_path) -> None:
    result = _service(db, tmp_path / "backups").create_backup()
    from pathlib import Path

    assert Path(result.path).exists()
    assert result.file_name.endswith(".db")
    assert result.size_bytes > 0


def test_backup_creates_dir_if_missing(db, tmp_path) -> None:
    dest = tmp_path / "does" / "not" / "exist"
    result = _service(db, dest).create_backup()
    from pathlib import Path

    assert Path(result.path).parent == dest


def test_backup_contains_source_data(db, tmp_path) -> None:
    result = _service(db, tmp_path / "backups").create_backup()
    conn = sqlite3.connect(result.path)
    try:
        rows = conn.execute("SELECT domain FROM websites").fetchall()
    finally:
        conn.close()
    assert ("example.com",) in rows


# --- Backup integrity + source integrity ------------------------------------


def test_backup_passes_integrity_check(db, tmp_path) -> None:
    result = _service(db, tmp_path / "backups").create_backup()
    conn = sqlite3.connect(result.path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_source_database_unaffected_by_backup(db, tmp_path) -> None:
    _service(db, tmp_path / "backups").create_backup()
    # The original database is still fully usable and its data intact.
    websites = WebsiteRepository(db).list_all()
    assert any(w.domain == "example.com" for w in websites)
    with db.connect() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# --- Never overwrite silently -----------------------------------------------


def test_backup_does_not_overwrite_named_existing_file(db, tmp_path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    existing = backups / "keep.db"
    existing.write_bytes(b"original-bytes")

    with pytest.raises(BackupError, match="already exists"):
        _service(db, backups).create_backup(filename="keep.db")

    assert existing.read_bytes() == b"original-bytes"  # untouched


def test_two_backups_do_not_collide(db, tmp_path) -> None:
    svc = _service(db, tmp_path / "backups")
    first = svc.create_backup(filename="same.db")
    # A second backup to the same name must not overwrite; it errors instead.
    with pytest.raises(BackupError):
        svc.create_backup(filename="same.db")
    # Auto-named backups are always distinct.
    a = svc.create_backup()
    b = svc.create_backup()
    assert a.file_name != b.file_name
    assert first.file_name == "same.db"


# --- Invalid destination ----------------------------------------------------


def test_invalid_destination_is_a_file(db, tmp_path) -> None:
    not_a_dir = tmp_path / "backups"
    not_a_dir.write_text("i am a file, not a directory")
    with pytest.raises(BackupError, match="not a directory"):
        _service(db, not_a_dir).create_backup()


def test_missing_source_database_errors(tmp_path) -> None:
    svc = BackupService(str(tmp_path / "nope.db"), str(tmp_path / "backups"))
    with pytest.raises(BackupError, match="does not exist"):
        svc.create_backup()


# --- Listing ----------------------------------------------------------------


def test_list_backups_reports_created_files(db, tmp_path) -> None:
    svc = _service(db, tmp_path / "backups")
    svc.create_backup()
    svc.create_backup()
    listed = svc.list_backups()
    assert len(listed) == 2
    assert all(item.size_bytes > 0 for item in listed)


def test_list_backups_empty_when_none(db, tmp_path) -> None:
    assert _service(db, tmp_path / "empty").list_backups() == []
