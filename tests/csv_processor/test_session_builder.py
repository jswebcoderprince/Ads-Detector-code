from __future__ import annotations

import pytest

from src.csv_processor.models import InvalidRecord, ProcessingResult
from src.csv_processor.session_builder import build_scan_session
from src.database.connection import Database
from src.database.repository import (
    ScanQueueRepository,
    WebsiteRepository,
)


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "test_ads_detector.db"))
    database.initialize()
    return database


def test_build_scan_session_only_persists_clean_domains(db: Database) -> None:
    result = ProcessingResult(
        source_file_name="leads.csv",
        detected_column="domain",
        total_rows=5,
        clean_domains=["example.com", "test.com"],
        invalid_records=[
            InvalidRecord(original_value="hello", reason="Invalid domain"),
            InvalidRecord(original_value="", reason="Missing value"),
        ],
        duplicate_count=1,
    )

    build_result = build_scan_session(db, result, scan_name="USA Roofing Campaign")

    assert build_result.queued_website_count == 2

    website_repo = WebsiteRepository(db)
    websites = website_repo.list_all()
    domains = {w.domain for w in websites}
    assert domains == {"example.com", "test.com"}
    # Invalid/duplicate values must never appear as website records.
    assert "hello" not in domains
    assert "" not in domains

    queue_repo = ScanQueueRepository(db)
    queue_items = queue_repo.list_by_scan(build_result.scan_session_id)
    assert len(queue_items) == 2
    assert all(item.status == "pending" for item in queue_items)


def test_build_scan_session_reuses_existing_website_records(db: Database) -> None:
    website_repo = WebsiteRepository(db)
    existing = website_repo.create(domain="example.com")

    result = ProcessingResult(
        source_file_name="leads.csv",
        detected_column="domain",
        total_rows=1,
        clean_domains=["example.com"],
    )
    build_scan_session(db, result, scan_name="Second Upload")

    # Must not create a duplicate website row for the same domain.
    all_websites = website_repo.list_all()
    assert len([w for w in all_websites if w.domain == "example.com"]) == 1
    assert all_websites[0].id == existing.id
