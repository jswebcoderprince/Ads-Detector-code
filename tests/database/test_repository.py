"""Tests for repository CRUD operations, per docs/TESTING.md Section 9."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ExportRepository,
    NoteRepository,
    RepositoryError,
    ScanSessionRepository,
    TagRepository,
    WebsiteRepository,
)


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "test_ads_detector.db"))
    database.initialize()
    return database


# --- Website ---------------------------------------------------------------


def test_website_create_and_get(db: Database) -> None:
    repo = WebsiteRepository(db)
    created = repo.create(domain="example.com", url="https://example.com")

    assert created.id is not None
    assert created.domain == "example.com"

    fetched = repo.get_by_id(created.id)
    assert fetched == created


def test_website_duplicate_domain_rejected(db: Database) -> None:
    repo = WebsiteRepository(db)
    repo.create(domain="example.com")
    with pytest.raises(RepositoryError):
        repo.create(domain="example.com")


def test_website_update_and_delete(db: Database) -> None:
    repo = WebsiteRepository(db)
    created = repo.create(domain="example.com")

    updated = repo.update(created.id, url="https://example.com/new")
    assert updated.url == "https://example.com/new"

    repo.delete(created.id)
    assert repo.get_by_id(created.id) is None


def test_website_search_matches_substring_case_insensitive(db: Database) -> None:
    repo = WebsiteRepository(db)
    repo.create(domain="roofing-pros.com")
    repo.create(domain="MyRoofing.io")
    repo.create(domain="plumbing.com")

    domains = {w.domain for w in repo.search("roof")}
    assert domains == {"roofing-pros.com", "MyRoofing.io"}


def test_website_search_no_match_returns_empty(db: Database) -> None:
    repo = WebsiteRepository(db)
    repo.create(domain="example.com")
    assert repo.search("nothing-here") == []


def test_website_search_empty_term_returns_empty(db: Database) -> None:
    repo = WebsiteRepository(db)
    repo.create(domain="example.com")
    assert repo.search("   ") == []


def test_website_search_treats_wildcards_literally(db: Database) -> None:
    repo = WebsiteRepository(db)
    repo.create(domain="example.com")
    # A bare '%' must not act as "match everything".
    assert repo.search("%") == []


# --- Scan Session ------------------------------------------------------------


def test_scan_session_create_and_update_status(db: Database) -> None:
    repo = ScanSessionRepository(db)
    session = repo.create(scan_name="USA Roofing Campaign", total_domains=1000)

    assert session.status == "pending"

    updated = repo.update_status(session.id, status="completed", completed_domains=930)
    assert updated.status == "completed"
    assert updated.completed_domains == 930
    assert updated.completed_at is not None


# --- Detection ---------------------------------------------------------------


def test_detection_requires_evidence(db: Database) -> None:
    website = WebsiteRepository(db).create(domain="example.com")
    repo = DetectionRepository(db)
    with pytest.raises(RepositoryError):
        repo.create(website_id=website.id, platform="Meta Pixel", evidence="")


def test_detection_create_and_list_by_website(db: Database) -> None:
    website = WebsiteRepository(db).create(domain="example.com")
    repo = DetectionRepository(db)
    repo.create(
        website_id=website.id, platform="Google Ads", evidence="googleadservices.com detected"
    )
    repo.create(website_id=website.id, platform="Meta Pixel", evidence="fbq() found")

    results = repo.list_by_website(website.id)
    assert len(results) == 2
    assert {d.platform for d in results} == {"Google Ads", "Meta Pixel"}


# --- Tag -----------------------------------------------------------------


def test_tag_assign_and_list_for_website(db: Database) -> None:
    website = WebsiteRepository(db).create(domain="example.com")
    tag_repo = TagRepository(db)
    tag = tag_repo.create(tag_name="Hot Lead")

    tag_repo.assign_to_website(website.id, tag.id)
    tags = tag_repo.list_for_website(website.id)

    assert len(tags) == 1
    assert tags[0].tag_name == "Hot Lead"

    tag_repo.remove_from_website(website.id, tag.id)
    assert tag_repo.list_for_website(website.id) == []


def test_tag_duplicate_name_rejected(db: Database) -> None:
    repo = TagRepository(db)
    repo.create(tag_name="Hot Lead")
    with pytest.raises(RepositoryError):
        repo.create(tag_name="Hot Lead")


# --- Note ------------------------------------------------------------------


def test_note_create_update_delete(db: Database) -> None:
    website = WebsiteRepository(db).create(domain="example.com")
    repo = NoteRepository(db)

    note = repo.create(website_id=website.id, note_text="Needs redesign discussion")
    assert note.note_text == "Needs redesign discussion"

    updated = repo.update(note.id, note_text="Called, follow up next week")
    assert updated.note_text == "Called, follow up next week"
    assert updated.updated_at is not None

    repo.delete(note.id)
    assert repo.get_by_id(note.id) is None


# --- Export History ----------------------------------------------------------


def test_export_history_create_and_list(db: Database) -> None:
    repo = ExportRepository(db)
    repo.create(file_name="roofing_leads.csv", export_type="filtered_results", record_count=200)

    records = repo.list_all()
    assert len(records) == 1
    assert records[0].file_name == "roofing_leads.csv"
    assert records[0].record_count == 200
