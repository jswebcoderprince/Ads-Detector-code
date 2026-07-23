"""Tests for the export service (FR-013 / FR-020).

Written before the implementation. The export must reuse the Phase 3 filtering
(ResultQueryService) so it always matches the on-screen results, include notes
and tags (FR-015 AC-005), guard against CSV injection, respect the row cap, and
record each export in the existing ``exports`` table.
"""

from __future__ import annotations

import csv
import io

import pytest

from src.database.connection import Database
from src.database.repository import (
    ExportRepository,
    NoteRepository,
    ScanResultRepository,
    ScanSessionRepository,
    StarRepository,
    TagRepository,
    WebsiteRepository,
    DetectionRepository,
)
from src.services.export import ExportService
from src.services.result_query import ResultFilter


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "export.db"))
    database.initialize()
    return database


@pytest.fixture()
def scan_id(db: Database) -> int:
    return ScanSessionRepository(db).create(scan_name="Export Test", total_domains=0).id


def seed(
    db,
    scan_id,
    domain,
    *,
    level=None,
    prospect=None,
    classification=None,
    platforms=(),
    starred=False,
    tags=(),
    note=None,
) -> int:
    w = WebsiteRepository(db).create(domain=domain)
    ScanResultRepository(db).create(
        website_id=w.id,
        scan_id=scan_id,
        ads_detected=bool(platforms),
        confidence_score=(90 if level else None),
        confidence_level=level,
        prospect_score=prospect,
        classification=classification,
    )
    for p in platforms:
        DetectionRepository(db).create(
            website_id=w.id, scan_id=scan_id, platform=p, evidence="[]", confidence=90
        )
    if starred:
        StarRepository(db).star(w.id)
    for t in tags:
        tag = TagRepository(db).get_or_create(t)
        TagRepository(db).assign_to_website(w.id, tag.id)
    if note:
        NoteRepository(db).create(website_id=w.id, note_text=note)
    return w.id


def _read_csv(text: str) -> tuple[list[str], list[dict]]:
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    return reader.fieldnames, rows


def _service(db) -> ExportService:
    return ExportService(db, max_rows=100000)


# --- Structure --------------------------------------------------------------


def test_export_has_header_and_row_per_result(db, scan_id) -> None:
    seed(db, scan_id, "a.com", platforms=("Google Ads",))
    seed(db, scan_id, "b.com", platforms=("Meta Pixel",))

    result = _service(db).export_csv(ResultFilter(scan_id=scan_id))
    header, rows = _read_csv(result.csv_text)

    assert "domain" in header and "prospect_score" in header
    assert result.record_count == 2
    assert {r["domain"] for r in rows} == {"a.com", "b.com"}


def test_empty_filter_result_yields_header_only(db, scan_id) -> None:
    seed(db, scan_id, "a.com", level="Low")
    result = _service(db).export_csv(ResultFilter(scan_id=scan_id, confidence_levels=["High"]))
    _, rows = _read_csv(result.csv_text)
    assert result.record_count == 0
    assert rows == []


# --- Reuses the Phase 3 filter (matches the on-screen results) --------------


def test_export_honors_confidence_filter(db, scan_id) -> None:
    seed(db, scan_id, "high.com", level="High", platforms=("Google Ads",))
    seed(db, scan_id, "low.com", level="Low", platforms=("Meta Pixel",))

    result = _service(db).export_csv(ResultFilter(scan_id=scan_id, confidence_levels=["High"]))
    _, rows = _read_csv(result.csv_text)
    assert {r["domain"] for r in rows} == {"high.com"}


def test_export_honors_tag_filter(db, scan_id) -> None:
    seed(db, scan_id, "tagged.com", tags=("Hot Lead",), platforms=("Google Ads",))
    seed(db, scan_id, "untagged.com", platforms=("Google Ads",))
    tag = TagRepository(db).get_by_name("Hot Lead")

    result = _service(db).export_csv(ResultFilter(scan_id=scan_id, tag_ids=[tag.id]))
    _, rows = _read_csv(result.csv_text)
    assert {r["domain"] for r in rows} == {"tagged.com"}


def test_export_record_count_matches_query_count(db, scan_id) -> None:
    for i in range(4):
        seed(db, scan_id, f"s{i}.com", level="High", platforms=("Google Ads",))
    seed(db, scan_id, "low.com", level="Low")

    from src.services.result_query import ResultQueryService

    f = ResultFilter(scan_id=scan_id, confidence_levels=["High"])
    result = _service(db).export_csv(f)
    assert result.record_count == ResultQueryService(db).count(f) == 4


# --- Notes and tags in the export (FR-015 AC-005) ---------------------------


def test_export_includes_tags_and_notes(db, scan_id) -> None:
    seed(
        db,
        scan_id,
        "a.com",
        platforms=("Google Ads",),
        tags=("Hot Lead", "Q3"),
        note="Call the owner Monday",
    )

    _, rows = _read_csv(_service(db).export_csv(ResultFilter(scan_id=scan_id)).csv_text)
    row = rows[0]
    assert "Hot Lead" in row["tags"] and "Q3" in row["tags"]
    assert "Call the owner Monday" in row["notes"]


def test_export_includes_platforms_and_scores(db, scan_id) -> None:
    seed(
        db,
        scan_id,
        "a.com",
        level="High",
        prospect=88,
        classification="Hot",
        platforms=("Google Ads", "Meta Pixel"),
        starred=True,
    )

    _, rows = _read_csv(_service(db).export_csv(ResultFilter(scan_id=scan_id)).csv_text)
    row = rows[0]
    assert "Google Ads" in row["platforms"] and "Meta Pixel" in row["platforms"]
    assert row["confidence_level"] == "High"
    assert row["prospect_score"] == "88"
    assert row["classification"] == "Hot"
    assert row["starred"] == "yes"


# --- CSV injection guard ----------------------------------------------------


@pytest.mark.parametrize("payload", ["=cmd()", "+1", "-2", "@ref", "=HYPERLINK(1)"])
def test_csv_injection_in_note_is_neutralized(db, scan_id, payload) -> None:
    seed(db, scan_id, "a.com", platforms=("Google Ads",), note=payload)
    _, rows = _read_csv(_service(db).export_csv(ResultFilter(scan_id=scan_id)).csv_text)
    # The dangerous leading character is prefixed so a spreadsheet won't execute it.
    assert rows[0]["notes"].startswith("'")
    assert payload in rows[0]["notes"]


def test_csv_injection_in_tag_is_neutralized(db, scan_id) -> None:
    seed(db, scan_id, "a.com", platforms=("Google Ads",), tags=("=danger",))
    _, rows = _read_csv(_service(db).export_csv(ResultFilter(scan_id=scan_id)).csv_text)
    assert rows[0]["tags"].startswith("'")


# --- Row cap ----------------------------------------------------------------


def test_export_respects_max_rows_cap(db, scan_id) -> None:
    for i in range(5):
        seed(db, scan_id, f"s{i}.com", platforms=("Google Ads",))

    capped = ExportService(db, max_rows=3).export_csv(ResultFilter(scan_id=scan_id))
    assert capped.record_count == 3
    assert capped.truncated is True


# --- Export history recorded ------------------------------------------------


def test_export_records_history_row(db, scan_id) -> None:
    seed(db, scan_id, "a.com", platforms=("Google Ads",))
    seed(db, scan_id, "b.com", platforms=("Meta Pixel",))

    _service(db).export_csv(ResultFilter(scan_id=scan_id))
    history = ExportRepository(db).list_all()
    assert len(history) == 1
    assert history[0].export_type == "csv"
    assert history[0].record_count == 2
    assert history[0].file_name.endswith(".csv")


def test_export_can_skip_history(db, scan_id) -> None:
    seed(db, scan_id, "a.com", platforms=("Google Ads",))
    _service(db).export_csv(ResultFilter(scan_id=scan_id), record_history=False)
    assert ExportRepository(db).list_all() == []
