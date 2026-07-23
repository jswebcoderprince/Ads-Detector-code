"""Tests for the dashboard aggregation service (FR-010)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanResultRepository,
    ScanSessionRepository,
    StarRepository,
    WebsiteRepository,
)
from src.services.dashboard import DashboardData, DashboardService


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "dash.db"))
    database.initialize()
    return database


def make_scan(db: Database, name: str) -> int:
    return ScanSessionRepository(db).create(scan_name=name, total_domains=0).id


def add_website_result(
    db: Database,
    scan_id: int,
    domain: str,
    *,
    ads: bool = True,
    level: str | None = None,
    classification: str | None = None,
    prospect: int | None = None,
    platforms: tuple[str, ...] = (),
    starred: bool = False,
    website_id: int | None = None,
) -> int:
    """Create (or reuse) a website and add a scan_result + detections."""
    if website_id is None:
        website_id = WebsiteRepository(db).create(domain=domain).id
    ScanResultRepository(db).create(
        website_id=website_id,
        scan_id=scan_id,
        ads_detected=ads,
        confidence_score=90 if level else None,
        confidence_level=level,
        prospect_score=prospect,
        classification=classification,
    )
    for platform in platforms:
        DetectionRepository(db).create(
            website_id=website_id,
            scan_id=scan_id,
            platform=platform,
            evidence="[]",
            confidence=90,
        )
    if starred:
        StarRepository(db).star(website_id)
    return website_id


@pytest.fixture()
def populated(db: Database) -> Database:
    scan = make_scan(db, "Campaign A")
    add_website_result(
        db,
        scan,
        "hot1.com",
        level="High",
        classification="Hot",
        prospect=90,
        platforms=("Google Ads", "Meta Pixel"),
        starred=True,
    )
    add_website_result(
        db,
        scan,
        "hot2.com",
        level="High",
        classification="Hot",
        prospect=85,
        platforms=("Google Ads",),
    )
    add_website_result(
        db,
        scan,
        "warm.com",
        level="Medium",
        classification="Warm",
        prospect=60,
        platforms=("Meta Pixel",),
    )
    add_website_result(
        db, scan, "cold.com", ads=False, classification="Cold", prospect=0, platforms=()
    )
    return db


def test_returns_dashboard_data(populated: Database) -> None:
    data = DashboardService(populated).summary()
    assert isinstance(data, DashboardData)


def test_summary_cards(populated: Database) -> None:
    data = DashboardService(populated).summary()
    assert data.total_websites_scanned == 4
    assert data.total_ads_detected == 3
    assert data.hot_prospects == 2
    assert data.starred_count == 1


def test_detection_stats_counts_websites_per_platform(populated: Database) -> None:
    data = DashboardService(populated).summary()
    stats = dict(data.detection_stats)
    assert stats["Google Ads"] == 2
    assert stats["Meta Pixel"] == 2
    # Ordered most-common first.
    assert data.detection_stats[0][1] >= data.detection_stats[-1][1]


def test_confidence_distribution(populated: Database) -> None:
    data = DashboardService(populated).summary()
    assert data.confidence_distribution == {"High": 2, "Medium": 1, "Low": 0}


def test_prospect_breakdown(populated: Database) -> None:
    data = DashboardService(populated).summary()
    assert data.prospect_breakdown == {"Hot": 2, "Warm": 1, "Cold": 1}


def test_recent_scans_listed_newest_first(db: Database) -> None:
    make_scan(db, "Older")
    make_scan(db, "Newer")
    data = DashboardService(db).summary()
    names = [s.scan_name for s in data.recent_scans]
    assert names[:2] == ["Newer", "Older"]


def test_empty_database_yields_zeroes(db: Database) -> None:
    data = DashboardService(db).summary()
    assert data.total_websites_scanned == 0
    assert data.total_ads_detected == 0
    assert data.hot_prospects == 0
    assert data.confidence_distribution == {"High": 0, "Medium": 0, "Low": 0}
    assert data.prospect_breakdown == {"Hot": 0, "Warm": 0, "Cold": 0}
    assert data.recent_scans == []


def test_rescan_counts_only_latest_result_per_website(db: Database) -> None:
    """A re-scanned website must not be double-counted in the cards."""
    website_id = WebsiteRepository(db).create(domain="repeat.com").id

    scan1 = make_scan(db, "First")
    add_website_result(
        db,
        scan1,
        "repeat.com",
        level="Medium",
        classification="Warm",
        prospect=60,
        website_id=website_id,
    )
    scan2 = make_scan(db, "Second")
    add_website_result(
        db,
        scan2,
        "repeat.com",
        level="High",
        classification="Hot",
        prospect=90,
        website_id=website_id,
    )

    data = DashboardService(db).summary()
    # One distinct website, reflecting only its latest (Hot) result.
    assert data.total_websites_scanned == 1
    assert data.hot_prospects == 1
    assert data.prospect_breakdown == {"Hot": 1, "Warm": 0, "Cold": 0}


def test_active_scan_reports_processing_session(db: Database) -> None:
    svc = DashboardService(db)
    assert svc.active_scan() is None

    scan_id = make_scan(db, "Running")
    ScanSessionRepository(db).update_status(scan_id, status="processing")
    active = svc.active_scan()
    assert active is not None
    assert active.scan_name == "Running"
