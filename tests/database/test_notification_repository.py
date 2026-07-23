"""Tests for NotificationRepository (Phase 5, Track A)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import NotificationRepository


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "notif.db"))
    database.initialize()
    return database


def test_create_and_get(db: Database) -> None:
    repo = NotificationRepository(db)
    created = repo.create("Scan completed", "'Camp' — 10/10 domains scanned.", "success")
    assert created.id is not None
    assert created.title == "Scan completed"
    assert created.type == "success"
    assert created.is_read is False  # new notifications default to unread

    fetched = repo.get_by_id(created.id)
    assert fetched == created


def test_list_all_newest_first(db: Database) -> None:
    repo = NotificationRepository(db)
    a = repo.create("A", "first", "success")
    b = repo.create("B", "second", "error")
    ids = [n.id for n in repo.list_all()]
    assert ids == [b.id, a.id]  # DESC by created_at, id


def test_unread_count(db: Database) -> None:
    repo = NotificationRepository(db)
    n1 = repo.create("A", "m", "success")
    repo.create("B", "m", "error")
    assert repo.unread_count() == 2
    repo.mark_read(n1.id)
    assert repo.unread_count() == 1


def test_mark_read_is_idempotent(db: Database) -> None:
    repo = NotificationRepository(db)
    n = repo.create("A", "m", "success")
    assert repo.mark_read(n.id).is_read is True
    assert repo.mark_read(n.id).is_read is True  # still fine, still read
    assert repo.unread_count() == 0


def test_delete(db: Database) -> None:
    repo = NotificationRepository(db)
    n = repo.create("A", "m", "success")
    repo.delete(n.id)
    assert repo.get_by_id(n.id) is None
    assert repo.unread_count() == 0


def test_get_missing_returns_none(db: Database) -> None:
    assert NotificationRepository(db).get_by_id(9999) is None
