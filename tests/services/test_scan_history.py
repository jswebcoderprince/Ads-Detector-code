"""Tests for the scan history service (FR-016).

Written before the implementation. History is derived entirely from existing
Phase 2 data (multiple scan_results + per-scan detections); no new table.
"""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.services.scan_history import ScanHistoryService


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "history.db"))
    database.initialize()
    return database


def add_scan(
    db,
    website_id,
    name,
    *,
    status="completed",
    level=None,
    prospect=None,
    classification=None,
    platforms=(),
):
    scan = ScanSessionRepository(db).create(scan_name=name, total_domains=1)
    ScanSessionRepository(db).update_status(scan.id, status=status)
    ScanResultRepository(db).create(
        website_id=website_id,
        scan_id=scan.id,
        ads_detected=bool(platforms),
        confidence_score=(90 if level else None),
        confidence_level=level,
        prospect_score=prospect,
        classification=classification,
    )
    for p in platforms:
        DetectionRepository(db).create(
            website_id=website_id, scan_id=scan.id, platform=p, evidence="[]", confidence=90
        )
    return scan.id


# --- Multiple scans ---------------------------------------------------------


def test_timeline_lists_all_scans_newest_first(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "First", prospect=60, classification="Warm", platforms=("Google Ads",))
    add_scan(
        db,
        w.id,
        "Second",
        prospect=90,
        classification="Hot",
        platforms=("Google Ads", "Meta Pixel"),
    )

    history = ScanHistoryService(db).timeline(w.id)
    assert history.domain == "x.com"
    assert [e.scan_name for e in history.entries] == ["Second", "First"]  # newest first
    assert history.entries[0].prospect_score == 90
    assert history.entries[0].classification == "Hot"


def test_entry_exposes_scan_metadata(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(
        db,
        w.id,
        "Only",
        status="completed",
        level="High",
        prospect=88,
        classification="Hot",
        platforms=("Google Ads",),
    )

    entry = ScanHistoryService(db).timeline(w.id).entries[0]
    assert entry.scan_name == "Only"
    assert entry.scan_status == "completed"
    assert entry.scan_date is not None
    assert entry.platforms == ["Google Ads"]
    assert entry.confidence_level == "High"


# --- No history -------------------------------------------------------------


def test_website_with_no_scans_has_empty_history(db) -> None:
    w = WebsiteRepository(db).create(domain="never.com")
    history = ScanHistoryService(db).timeline(w.id)
    assert history.entries == []


def test_unknown_website_returns_none(db) -> None:
    assert ScanHistoryService(db).timeline(9999) is None


# --- First entry is a baseline (no change) ----------------------------------


def test_first_scan_has_no_change(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "First", prospect=60, classification="Warm", platforms=("Google Ads",))
    history = ScanHistoryService(db).timeline(w.id)
    assert history.entries[-1].change is None  # oldest entry, baseline


# --- Detection change -------------------------------------------------------


def test_detects_added_and_removed_platforms_between_scans(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "Before", platforms=("Google Ads", "Meta Pixel"))
    add_scan(db, w.id, "After", platforms=("Google Ads", "TikTok Pixel"))

    newest = ScanHistoryService(db).timeline(w.id).entries[0]  # "After"
    assert newest.change is not None
    assert newest.change.added_platforms == ["TikTok Pixel"]
    assert newest.change.removed_platforms == ["Meta Pixel"]


def test_no_detection_change_reported_when_platforms_stable(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "A", platforms=("Google Ads",))
    add_scan(db, w.id, "B", platforms=("Google Ads",))

    newest = ScanHistoryService(db).timeline(w.id).entries[0]
    assert newest.change.added_platforms == []
    assert newest.change.removed_platforms == []


# --- Score / classification change ------------------------------------------


def test_reports_prospect_and_classification_change(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "Before", prospect=60, classification="Warm", platforms=("Google Ads",))
    add_scan(db, w.id, "After", prospect=90, classification="Hot", platforms=("Google Ads",))

    change = ScanHistoryService(db).timeline(w.id).entries[0].change
    assert change.prospect_delta == 30
    assert change.classification_changed is True
    assert change.previous_classification == "Warm"


def test_reports_confidence_level_change(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "Before", level="Medium", platforms=("Google Ads",))
    add_scan(db, w.id, "After", level="High", platforms=("Google Ads",))

    change = ScanHistoryService(db).timeline(w.id).entries[0].change
    assert change.confidence_level_changed is True


def test_to_dict_shape(db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    add_scan(db, w.id, "A", prospect=60, classification="Warm", platforms=("Google Ads",))
    add_scan(db, w.id, "B", prospect=90, classification="Hot", platforms=("Google Ads",))

    data = ScanHistoryService(db).timeline(w.id).to_dict()
    assert data["domain"] == "x.com"
    assert len(data["entries"]) == 2
    entry = data["entries"][0]
    assert {
        "scan_id",
        "scan_name",
        "scan_date",
        "scan_status",
        "platforms",
        "confidence_score",
        "confidence_level",
        "prospect_score",
        "classification",
        "change",
    } <= set(entry)
