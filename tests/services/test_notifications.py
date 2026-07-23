"""Tests for NotificationService (Phase 5, Track A)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.services.notifications import TYPE_ERROR, TYPE_SUCCESS, NotificationService


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "notif_svc.db"))
    database.initialize()
    return database


def test_notify_scan_completed(db: Database) -> None:
    n = NotificationService(db).notify_scan_completed(
        "USA Roofing", completed=8, failed=2, total=10
    )
    assert n.type == TYPE_SUCCESS
    assert n.title == "Scan completed"
    assert "USA Roofing" in n.message
    assert "8/10" in n.message and "2 failed" in n.message


def test_notify_scan_completed_hides_failed_when_zero(db: Database) -> None:
    n = NotificationService(db).notify_scan_completed("Clean", completed=5, failed=0, total=5)
    assert "failed" not in n.message


def test_notify_scan_failed(db: Database) -> None:
    n = NotificationService(db).notify_scan_failed("Broken", failed=5, total=5)
    assert n.type == TYPE_ERROR
    assert n.title == "Scan failed"
    assert "Broken" in n.message


def test_notify_scan_finished_picks_completed(db: Database) -> None:
    svc = NotificationService(db)
    n = svc.notify_scan_finished("Mixed", completed=7, failed=3, total=10)
    assert n.type == TYPE_SUCCESS  # some succeeded -> completion


def test_notify_scan_finished_picks_failed_when_none_completed(db: Database) -> None:
    svc = NotificationService(db)
    n = svc.notify_scan_finished("AllFail", completed=0, failed=4, total=4)
    assert n.type == TYPE_ERROR


def test_notify_scan_finished_empty_scan_is_completion(db: Database) -> None:
    # total == 0: nothing to fail; treat as a (trivial) completion, not failure.
    n = NotificationService(db).notify_scan_finished("Empty", completed=0, failed=0, total=0)
    assert n.type == TYPE_SUCCESS


def test_list_unread_and_mark_read(db: Database) -> None:
    svc = NotificationService(db)
    svc.notify_scan_completed("A", completed=1, failed=0, total=1)
    second = svc.notify_scan_failed("B", failed=1, total=1)
    assert svc.unread_count() == 2
    assert len(svc.list()) == 2
    svc.mark_read(second.id)
    assert svc.unread_count() == 1
