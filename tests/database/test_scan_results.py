"""Tests for ScanResultRepository, detection confidence, and migrations."""

from __future__ import annotations

import sqlite3

import pytest

from src.database.connection import Database
from src.database.migrations import apply_migrations
from src.database.repository import (
    DetectionRepository,
    RepositoryError,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "scan_results.db"))
    database.initialize()
    return database


@pytest.fixture()
def website_and_scan(db: Database) -> tuple[int, int]:
    website = WebsiteRepository(db).create(domain="example.com")
    session = ScanSessionRepository(db).create(scan_name="Test", total_domains=1)
    return website.id, session.id  # type: ignore[return-value]


# --- ScanResultRepository ---------------------------------------------------


def test_create_and_read_scan_result(db: Database, website_and_scan) -> None:
    website_id, scan_id = website_and_scan
    repo = ScanResultRepository(db)

    created = repo.create(
        website_id=website_id, scan_id=scan_id, ads_detected=True, confidence_score=92
    )

    assert created.id is not None
    assert created.ads_detected is True
    assert created.confidence_score == 92
    assert repo.get_by_id(created.id) == created


def test_prospect_score_left_unset(db: Database, website_and_scan) -> None:
    """KNOWN_LIMITATIONS §13: no lead qualification exists yet to populate it."""
    website_id, scan_id = website_and_scan
    result = ScanResultRepository(db).create(
        website_id=website_id, scan_id=scan_id, ads_detected=False
    )
    assert result.prospect_score is None


def test_get_for_website_in_scan(db: Database, website_and_scan) -> None:
    website_id, scan_id = website_and_scan
    repo = ScanResultRepository(db)
    repo.create(website_id=website_id, scan_id=scan_id, ads_detected=True)

    assert repo.get_for_website_in_scan(website_id, scan_id) is not None
    assert repo.get_for_website_in_scan(website_id, 9999) is None


def test_list_by_scan_orders_by_confidence(db: Database) -> None:
    scan_id = ScanSessionRepository(db).create(scan_name="T", total_domains=3).id
    repo = ScanResultRepository(db)
    websites = WebsiteRepository(db)

    for domain, score in (("low.com", 20), ("high.com", 95), ("mid.com", 60)):
        website = websites.create(domain=domain)
        repo.create(
            website_id=website.id,  # type: ignore[arg-type]
            scan_id=scan_id,  # type: ignore[arg-type]
            ads_detected=True,
            confidence_score=score,
        )

    scores = [r.confidence_score for r in repo.list_by_scan(scan_id)]  # type: ignore[arg-type]
    assert scores == [95, 60, 20]


def test_list_by_scan_paginates(db: Database) -> None:
    scan_id = ScanSessionRepository(db).create(scan_name="T", total_domains=5).id
    repo = ScanResultRepository(db)
    websites = WebsiteRepository(db)

    for index in range(5):
        website = websites.create(domain=f"site{index}.com")
        repo.create(
            website_id=website.id,  # type: ignore[arg-type]
            scan_id=scan_id,  # type: ignore[arg-type]
            ads_detected=True,
            confidence_score=50,
        )

    assert len(repo.list_by_scan(scan_id, limit=2)) == 2  # type: ignore[arg-type]
    assert len(repo.list_by_scan(scan_id, limit=2, offset=4)) == 1  # type: ignore[arg-type]


def test_foreign_key_enforced(db: Database) -> None:
    with pytest.raises(RepositoryError):
        ScanResultRepository(db).create(website_id=9999, scan_id=9999, ads_detected=True)


# --- Detection confidence ---------------------------------------------------


def test_detection_stores_confidence(db: Database, website_and_scan) -> None:
    website_id, _ = website_and_scan
    detection = DetectionRepository(db).create(
        website_id=website_id,
        platform="Meta Pixel",
        evidence='[{"rule_id": "META_PIXEL_001"}]',
        confidence=93,
    )
    assert detection.confidence == 93


@pytest.mark.parametrize("confidence", [0, -1, 101])
def test_detection_rejects_out_of_range_confidence(
    db: Database, website_and_scan, confidence: int
) -> None:
    """0 means 'not detected' and must never exist as a stored row."""
    website_id, _ = website_and_scan
    with pytest.raises(RepositoryError, match="between 1 and 100"):
        DetectionRepository(db).create(
            website_id=website_id,
            platform="Meta Pixel",
            evidence="[]",
            confidence=confidence,
        )


def test_detection_stores_scan_id(db: Database, website_and_scan) -> None:
    website_id, scan_id = website_and_scan
    detection = DetectionRepository(db).create(
        website_id=website_id,
        platform="Meta Pixel",
        evidence="[]",
        confidence=90,
        scan_id=scan_id,
    )
    assert detection.scan_id == scan_id


def test_delete_by_website_and_scan_is_scoped_to_one_scan(db: Database, website_and_scan) -> None:
    """A2: deleting one scan's detections must leave other scans intact."""
    website_id, scan_a = website_and_scan
    scan_b = ScanSessionRepository(db).create(scan_name="Second", total_domains=1).id
    repo = DetectionRepository(db)

    repo.create(
        website_id=website_id, platform="Meta Pixel", evidence="[]", confidence=90, scan_id=scan_a
    )
    repo.create(
        website_id=website_id, platform="Google Ads", evidence="[]", confidence=80, scan_id=scan_b
    )  # type: ignore[arg-type]

    assert repo.delete_by_website_and_scan(website_id, scan_a) == 1
    assert repo.list_by_website_and_scan(website_id, scan_a) == []
    remaining = repo.list_by_website_and_scan(website_id, scan_b)  # type: ignore[arg-type]
    assert len(remaining) == 1
    assert remaining[0].platform == "Google Ads"


# --- Migrations -------------------------------------------------------------


def test_initialize_is_idempotent(tmp_path) -> None:
    path = str(tmp_path / "twice.db")
    Database(database_path=path).initialize()
    Database(database_path=path).initialize()  # must not raise

    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        versions = [row["version"] for row in conn.execute("SELECT version FROM schema_migrations")]

    assert versions == sorted(set(versions))


def test_migration_upgrades_a_pre_existing_database(tmp_path) -> None:
    """A Phase-1-era database must gain every later column and table cleanly."""
    path = str(tmp_path / "legacy.db")

    # Simulate the original schema: detections without confidence or scan_id,
    # scan_results without error_message/duration_ms, no scan_artifacts, and
    # websites without the Phase 3 star columns. (A real database always has a
    # websites table; migration 005 ALTERs it.)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE websites (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "domain TEXT NOT NULL UNIQUE, url TEXT, created_at DATETIME)"
        )
        conn.execute(
            "CREATE TABLE detections (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "website_id INTEGER NOT NULL, platform TEXT NOT NULL, "
            "evidence TEXT NOT NULL, detected_at DATETIME)"
        )
        conn.execute(
            "CREATE TABLE scan_results (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "website_id INTEGER NOT NULL, scan_id INTEGER NOT NULL, "
            "ads_detected BOOLEAN, confidence_score INTEGER, "
            "prospect_score INTEGER, created_at DATETIME)"
        )
        conn.commit()

        applied = apply_migrations(conn)
        conn.commit()

        detection_cols = {row["name"] for row in conn.execute("PRAGMA table_info(detections)")}
        result_cols = {row["name"] for row in conn.execute("PRAGMA table_info(scan_results)")}
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    assert {1, 2, 3, 4} <= set(applied)
    assert {"confidence", "scan_id"} <= detection_cols
    assert {"error_message", "duration_ms"} <= result_cols
    assert "scan_artifacts" in tables


def test_migrations_are_not_reapplied(tmp_path) -> None:
    path = str(tmp_path / "once.db")
    database = Database(database_path=path)
    database.initialize()

    with database.connect() as conn:
        second_run = apply_migrations(conn)

    assert second_run == []
