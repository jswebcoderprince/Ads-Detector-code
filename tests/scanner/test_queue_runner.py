"""Integration tests for the scan queue pipeline.

Covers the full path from a queued domain to stored detections, using a
stub scanner so the pipeline is exercised without a browser. This is the
"end-to-end vertical slice" docs/DEVELOPMENT_ROADMAP.md ("Technical
Considerations") asks to validate before breadth is added.
"""

from __future__ import annotations

from typing import Sequence

import pytest

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.detection.engine import DetectionEngine
from src.detection.ruleset import load_ruleset
from src.scanner.models import STATUS_COMPLETED, STATUS_FAILED, ScanArtifacts, ScanOutcome
from src.scanner.queue_runner import ScanQueueRunner

SHIPPED_RULES = "src/detection/rules"


class StubScanner:
    """Returns scripted outcomes instead of driving a browser."""

    def __init__(self, outcomes_by_domain: dict[str, ScanOutcome]) -> None:
        self._outcomes = outcomes_by_domain
        self.batches: list[list[str]] = []

    def scan_domains(self, domains: Sequence[str]) -> list[ScanOutcome]:
        self.batches.append(list(domains))
        return [
            self._outcomes.get(
                domain,
                ScanOutcome(domain=domain, status=STATUS_FAILED, error_message="not scripted"),
            )
            for domain in domains
        ]


def meta_pixel_outcome(domain: str) -> ScanOutcome:
    return ScanOutcome(
        domain=domain,
        status=STATUS_COMPLETED,
        artifacts=ScanArtifacts(
            domain=domain,
            html="<html></html>",
            request_urls=["https://www.facebook.com/tr?id=1&ev=PageView"],
            inline_scripts=["fbq('init','1');"],
            cookie_names=["_fbp"],
        ),
    )


def clean_outcome(domain: str) -> ScanOutcome:
    return ScanOutcome(
        domain=domain,
        status=STATUS_COMPLETED,
        artifacts=ScanArtifacts(
            domain=domain,
            html="<html><body>plain</body></html>",
            script_urls=[f"https://{domain}/app.js"],
        ),
    )


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "queue_runner.db"))
    database.initialize()
    return database


@pytest.fixture()
def engine() -> DetectionEngine:
    return DetectionEngine(load_ruleset(SHIPPED_RULES))


def seed_session(db: Database, domains: list[str]) -> tuple[int, dict[str, int]]:
    websites = WebsiteRepository(db)
    sessions = ScanSessionRepository(db)
    queue = ScanQueueRepository(db)

    session = sessions.create(scan_name="Test Scan", total_domains=len(domains))
    website_ids = {domain: websites.create(domain=domain).id for domain in domains}
    queue.bulk_create(session.id, list(website_ids.values()))  # type: ignore[arg-type]

    return session.id, website_ids  # type: ignore[return-value]


def test_full_pipeline_stores_detections_and_results(db: Database, engine) -> None:
    scan_id, website_ids = seed_session(db, ["shop.example"])
    scanner = StubScanner({"shop.example": meta_pixel_outcome("shop.example")})

    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.completed == 1
    assert summary.failed == 0
    assert summary.websites_with_ads == 1
    assert summary.total_detections >= 1

    detections = DetectionRepository(db).list_by_website(website_ids["shop.example"])
    platforms = {detection.platform for detection in detections}
    assert "Meta Pixel" in platforms

    meta = next(d for d in detections if d.platform == "Meta Pixel")
    assert meta.confidence is not None and 1 <= meta.confidence <= 100
    assert "META_PIXEL" in meta.evidence  # evidence JSON names the rules

    result = ScanResultRepository(db).get_for_website_in_scan(website_ids["shop.example"], scan_id)
    assert result is not None
    assert result.ads_detected is True
    assert result.confidence_score == meta.confidence


def test_clean_site_recorded_with_no_detections(db: Database, engine) -> None:
    scan_id, website_ids = seed_session(db, ["plain.example"])
    scanner = StubScanner({"plain.example": clean_outcome("plain.example")})

    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.completed == 1
    assert summary.websites_with_ads == 0

    result = ScanResultRepository(db).get_for_website_in_scan(website_ids["plain.example"], scan_id)
    assert result is not None
    assert result.ads_detected is False
    assert result.confidence_score is None


def test_failed_scan_marked_failed_without_result_row(db: Database, engine) -> None:
    scan_id, website_ids = seed_session(db, ["broken.example"])
    scanner = StubScanner(
        {
            "broken.example": ScanOutcome(
                domain="broken.example",
                status=STATUS_FAILED,
                error_message="Unable to reach site.",
            )
        }
    )

    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.failed == 1
    assert summary.completed == 0

    queue_items = ScanQueueRepository(db).list_by_scan(scan_id)
    assert queue_items[0].status == "failed"

    assert (
        ScanResultRepository(db).get_for_website_in_scan(website_ids["broken.example"], scan_id)
        is None
    )


def test_mixed_batch_isolates_failures(db: Database, engine) -> None:
    domains = ["good.example", "broken.example", "plain.example"]
    scan_id, _ = seed_session(db, domains)
    scanner = StubScanner(
        {
            "good.example": meta_pixel_outcome("good.example"),
            "broken.example": ScanOutcome(
                domain="broken.example", status=STATUS_FAILED, error_message="timeout"
            ),
            "plain.example": clean_outcome("plain.example"),
        }
    )

    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.completed == 2
    assert summary.failed == 1
    assert summary.websites_with_ads == 1


def test_session_counters_updated_on_completion(db: Database, engine) -> None:
    domains = ["a.example", "b.example"]
    scan_id, _ = seed_session(db, domains)
    scanner = StubScanner({domain: clean_outcome(domain) for domain in domains})

    ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    session = ScanSessionRepository(db).get_by_id(scan_id)
    assert session is not None
    assert session.status == "completed"
    assert session.completed_domains == 2
    assert session.failed_domains == 0
    assert session.completed_at is not None


def test_rescan_replaces_rather_than_accumulates(db: Database, engine) -> None:
    """docs/CONFIDENCE_SCORING.md: scores are never carried over between scans."""
    scan_id, website_ids = seed_session(db, ["shop.example"])
    website_id = website_ids["shop.example"]

    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)
    first_count = len(DetectionRepository(db).list_by_website(website_id))
    assert first_count >= 1

    # The site removes its pixel; a second scan must reflect that.
    second_scan = ScanSessionRepository(db).create(scan_name="Rescan", total_domains=1)
    ScanQueueRepository(db).bulk_create(second_scan.id, [website_id])  # type: ignore[arg-type]
    ScanQueueRunner(
        db, StubScanner({"shop.example": clean_outcome("shop.example")}), engine
    ).run_scan_session(
        second_scan.id
    )  # type: ignore[arg-type]

    assert DetectionRepository(db).list_by_website(website_id) == []


def test_batching_splits_large_queues(db: Database, engine) -> None:
    domains = [f"site{index}.example" for index in range(7)]
    scan_id, _ = seed_session(db, domains)
    scanner = StubScanner({domain: clean_outcome(domain) for domain in domains})

    ScanQueueRunner(db, scanner, engine, batch_size=3).run_scan_session(scan_id)

    assert [len(batch) for batch in scanner.batches] == [3, 3, 1]


def test_already_completed_items_are_not_rescanned(db: Database, engine) -> None:
    """An interrupted run resumes rather than starting over."""
    domains = ["a.example", "b.example"]
    scan_id, _ = seed_session(db, domains)

    queue = ScanQueueRepository(db)
    first_item = queue.list_by_scan(scan_id)[0]
    queue.update_status(first_item.id, "completed")  # type: ignore[arg-type]

    scanner = StubScanner({domain: clean_outcome(domain) for domain in domains})
    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.total == 1
    assert scanner.batches == [["b.example"]]


def test_unknown_session_rejected(db: Database, engine) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        ScanQueueRunner(db, StubScanner({}), engine).run_scan_session(9999)
