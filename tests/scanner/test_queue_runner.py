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
    ScanArtifactRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.detection.engine import DetectionEngine
from src.detection.ruleset import load_ruleset
from src.scanner.models import (
    STATUS_BLOCKED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    ScanArtifacts,
    ScanOutcome,
)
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


def blocked_outcome(domain: str) -> ScanOutcome:
    return ScanOutcome(domain=domain, status=STATUS_BLOCKED, error_message="blocked")


# --- Notification trigger on completion (Phase 5, Track A) -------------------


def test_completion_emits_scan_completed_notification(db: Database, engine) -> None:
    from src.database.repository import NotificationRepository
    from src.services.notifications import NotificationService

    scan_id, _ = seed_session(db, ["shop.example"])
    scanner = StubScanner({"shop.example": meta_pixel_outcome("shop.example")})

    ScanQueueRunner(db, scanner, engine, notifier=NotificationService(db)).run_scan_session(scan_id)

    notes = NotificationRepository(db).list_all()
    assert len(notes) == 1
    assert notes[0].type == "success"
    assert notes[0].title == "Scan completed"
    assert "Test Scan" in notes[0].message


def test_all_failed_emits_scan_failed_notification(db: Database, engine) -> None:
    from src.database.repository import NotificationRepository
    from src.services.notifications import NotificationService

    scan_id, _ = seed_session(db, ["broken.example"])
    # not scripted -> StubScanner returns a failed outcome for this domain
    scanner = StubScanner({})

    ScanQueueRunner(db, scanner, engine, notifier=NotificationService(db)).run_scan_session(scan_id)

    notes = NotificationRepository(db).list_all()
    assert len(notes) == 1
    assert notes[0].type == "error"
    assert notes[0].title == "Scan failed"


def test_no_notifier_means_no_notifications(db: Database, engine) -> None:
    from src.database.repository import NotificationRepository

    scan_id, _ = seed_session(db, ["shop.example"])
    scanner = StubScanner({"shop.example": meta_pixel_outcome("shop.example")})

    # Default runner (no notifier) must not create notifications.
    ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)
    assert NotificationRepository(db).list_all() == []


def test_cancelled_scan_emits_no_notification(db: Database, engine) -> None:
    from src.database.repository import NotificationRepository
    from src.services.notifications import NotificationService

    scan_id, _ = seed_session(db, ["a.example", "b.example"])
    scanner = StubScanner(
        {"a.example": clean_outcome("a.example"), "b.example": clean_outcome("b.example")}
    )

    # Cancel immediately: the run stops before finishing -> no notification.
    ScanQueueRunner(db, scanner, engine, notifier=NotificationService(db)).run_scan_session(
        scan_id, should_cancel=lambda: True
    )
    assert NotificationRepository(db).list_all() == []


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


def test_failed_scan_records_reason(db: Database, engine) -> None:
    """FR-006 'Failed Scan Behavior': a failed scan must save its reason."""
    scan_id, website_ids = seed_session(db, ["broken.example"])
    scanner = StubScanner(
        {
            "broken.example": ScanOutcome(
                domain="broken.example",
                status=STATUS_FAILED,
                error_message="Unable to reach site.",
                duration_ms=1200,
            )
        }
    )

    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    assert summary.failed == 1
    assert summary.completed == 0

    queue_items = ScanQueueRepository(db).list_by_scan(scan_id)
    assert queue_items[0].status == "failed"

    result = ScanResultRepository(db).get_for_website_in_scan(
        website_ids["broken.example"], scan_id
    )
    assert result is not None
    assert result.ads_detected is False
    assert result.error_message == "Unable to reach site."
    assert result.duration_ms == 1200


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


def test_rescan_preserves_prior_scan_history(db: Database, engine) -> None:
    """A2: re-scans must not destroy earlier scans' detections (FR-016).

    "Scores are not carried over" (docs/CONFIDENCE_SCORING.md) is satisfied by
    attributing each scan's detections to its own scan_id and reading the
    current scan, not by deleting the previous scan's rows.
    """
    scan_id, website_ids = seed_session(db, ["shop.example"])
    website_id = website_ids["shop.example"]
    detections = DetectionRepository(db)

    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)
    first = detections.list_by_website_and_scan(website_id, scan_id)
    assert any(d.platform == "Meta Pixel" for d in first)

    # The site removes its pixel; a second scan reflects that for its own id...
    second_scan = ScanSessionRepository(db).create(scan_name="Rescan", total_domains=1)
    ScanQueueRepository(db).bulk_create(second_scan.id, [website_id])  # type: ignore[arg-type]
    ScanQueueRunner(
        db, StubScanner({"shop.example": clean_outcome("shop.example")}), engine
    ).run_scan_session(
        second_scan.id
    )  # type: ignore[arg-type]

    # ...while the first scan's history is left intact.
    assert detections.list_by_website_and_scan(website_id, second_scan.id) == []
    assert any(
        d.platform == "Meta Pixel" for d in detections.list_by_website_and_scan(website_id, scan_id)
    )


def test_reprocessing_same_scan_is_idempotent(db: Database, engine) -> None:
    """Re-running a scan (e.g. after reclaim) replaces its own rows, not dup."""
    scan_id, website_ids = seed_session(db, ["shop.example"])
    website_id = website_ids["shop.example"]

    def run() -> None:
        # Reset the item to pending so the runner reprocesses it.
        queue = ScanQueueRepository(db)
        for item in queue.list_by_scan(scan_id):
            queue.update_status(item.id, "pending")  # type: ignore[arg-type]
        ScanQueueRunner(
            db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
        ).run_scan_session(scan_id)

    run()
    first = DetectionRepository(db).list_by_website_and_scan(website_id, scan_id)
    run()
    second = DetectionRepository(db).list_by_website_and_scan(website_id, scan_id)

    assert len(first) == len(second)  # not doubled
    results = ScanResultRepository(db).list_by_website(website_id)
    assert len([r for r in results if r.scan_id == scan_id]) == 1  # single result row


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

    # Only the still-pending domain is scanned; the pre-completed one is not.
    assert scanner.batches == [["b.example"]]
    # Summary counts are DB-derived, so both items are reflected as completed.
    assert summary.total == 2
    assert summary.completed == 2


def test_unknown_session_rejected(db: Database, engine) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        ScanQueueRunner(db, StubScanner({}), engine).run_scan_session(9999)


# --- D1: interrupted scans must not strand queue items ----------------------


def test_stranded_processing_item_is_reclaimed_on_resume(db: Database, engine) -> None:
    scan_id, _ = seed_session(db, ["a.example", "b.example"])
    queue = ScanQueueRepository(db)

    # Simulate a crash mid-scan: one item left stuck in 'processing'.
    stuck = queue.list_by_scan(scan_id)[0]
    queue.update_status(stuck.id, "processing")  # type: ignore[arg-type]

    scanner = StubScanner({d: clean_outcome(d) for d in ("a.example", "b.example")})
    ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    statuses = [item.status for item in queue.list_by_scan(scan_id)]
    assert statuses == ["completed", "completed"]  # nothing left stranded


# --- D2: counters must stay correct across a resume -------------------------


def test_counters_correct_after_resume(db: Database, engine) -> None:
    domains = ["a.example", "b.example"]
    scan_id, _ = seed_session(db, domains)
    queue = ScanQueueRepository(db)

    # First "run" already completed one item before an interruption.
    first = queue.list_by_scan(scan_id)[0]
    queue.update_status(first.id, "completed")  # type: ignore[arg-type]

    scanner = StubScanner({d: clean_outcome(d) for d in domains})
    summary = ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    # Two domains done in total, not just the one this run scanned.
    assert summary.completed == 2
    assert summary.total == 2
    session = ScanSessionRepository(db).get_by_id(scan_id)
    assert session.completed_domains == 2  # type: ignore[union-attr]


# --- D3: duplicate queued domains ------------------------------------------


def test_duplicate_queue_items_both_reach_terminal_status(db: Database, engine) -> None:
    scan_id, _ = seed_session(db, ["shop.example"])
    website_id = WebsiteRepository(db).get_by_domain("shop.example").id
    queue = ScanQueueRepository(db)
    # Queue the same website a second time.
    queue.create(scan_id, website_id)  # type: ignore[arg-type]

    scanner = StubScanner({"shop.example": meta_pixel_outcome("shop.example")})
    ScanQueueRunner(db, scanner, engine).run_scan_session(scan_id)

    statuses = [item.status for item in queue.list_by_scan(scan_id)]
    assert statuses == ["completed", "completed"]  # neither stranded
    # The domain is scanned once even though it was queued twice.
    assert scanner.batches[0].count("shop.example") == 1


# --- D4: blocked pages persisted correctly ----------------------------------


def test_blocked_site_not_recorded_as_clean(db: Database, engine) -> None:
    scan_id, website_ids = seed_session(db, ["cf.example"])
    blocked = ScanOutcome(
        domain="cf.example",
        status=STATUS_BLOCKED,
        artifacts=ScanArtifacts(domain="cf.example", status_code=403, html="<html>no</html>"),
        error_message="Blocked: server returned HTTP 403.",
    )
    summary = ScanQueueRunner(db, StubScanner({"cf.example": blocked}), engine).run_scan_session(
        scan_id
    )

    assert summary.blocked == 1
    assert summary.completed == 0
    assert summary.websites_with_ads == 0

    queue_status = ScanQueueRepository(db).list_by_scan(scan_id)[0].status
    assert queue_status == "blocked"

    result = ScanResultRepository(db).get_for_website_in_scan(website_ids["cf.example"], scan_id)
    assert result is not None
    assert result.ads_detected is False
    assert "403" in (result.error_message or "")


# --- A1: raw artifacts are persisted ----------------------------------------


def test_completed_scan_persists_artifacts(db: Database, engine) -> None:
    scan_id, website_ids = seed_session(db, ["shop.example"])
    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)

    art = ScanArtifactRepository(db).get_for_website_in_scan(scan_id, website_ids["shop.example"])
    assert art is not None
    assert "facebook.com/tr" in " ".join(art.request_urls)
    assert art.cookie_names == ["_fbp"]


def test_artifacts_enable_redetection_without_rescan(db: Database, engine) -> None:
    """The point of A1: detection can be re-run from stored artifacts."""
    scan_id, website_ids = seed_session(db, ["shop.example"])
    website_id = website_ids["shop.example"]
    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)

    stored = ScanArtifactRepository(db).get_for_website_in_scan(scan_id, website_id)
    # Rebuild the signal map from stored artifacts and re-run detection.
    replay = ScanArtifacts(
        domain="shop.example",
        html=stored.html,
        request_urls=stored.request_urls,
        inline_scripts=stored.inline_scripts,
        cookie_names=stored.cookie_names,
    )
    platforms = {d.platform for d in engine.analyze(replay.signal_map())}
    assert "Meta Pixel" in platforms


# --- Prospect scoring wired into persistence (Phase 3 Stage A -> API) --------


def test_live_scan_creates_fully_scored_result(db: Database, engine) -> None:
    """Every completed result gets confidence_level, prospect_score, classification."""
    scan_id, website_ids = seed_session(db, ["shop.example"])
    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)

    result = ScanResultRepository(db).get_for_website_in_scan(website_ids["shop.example"], scan_id)
    assert result is not None
    assert result.ads_detected is True
    assert result.confidence_score is not None
    assert result.confidence_level in ("High", "Medium", "Low")
    assert result.prospect_score is not None and 0 <= result.prospect_score <= 100
    assert result.classification in ("Hot", "Warm", "Cold")


def test_clean_completed_site_is_cold_zero(db: Database, engine) -> None:
    """A completed scan with no detections is a Cold prospect scored 0."""
    scan_id, website_ids = seed_session(db, ["plain.example"])
    ScanQueueRunner(
        db, StubScanner({"plain.example": clean_outcome("plain.example")}), engine
    ).run_scan_session(scan_id)

    result = ScanResultRepository(db).get_for_website_in_scan(website_ids["plain.example"], scan_id)
    assert result.ads_detected is False
    assert result.prospect_score == 0
    assert result.classification == "Cold"
    assert result.confidence_level is None  # no detections -> no confidence label


def test_failed_scan_has_no_scores(db: Database, engine) -> None:
    """A failed scan carries an error but no prospect/confidence scores."""
    scan_id, website_ids = seed_session(db, ["broken.example"])
    ScanQueueRunner(
        db,
        StubScanner(
            {
                "broken.example": ScanOutcome(
                    domain="broken.example", status=STATUS_FAILED, error_message="timeout"
                )
            }
        ),
        engine,
    ).run_scan_session(scan_id)

    result = ScanResultRepository(db).get_for_website_in_scan(
        website_ids["broken.example"], scan_id
    )
    assert result.error_message == "timeout"
    assert result.prospect_score is None
    assert result.classification is None
    assert result.confidence_level is None


def test_backfill_scoring_from_stored_artifacts(db: Database, engine) -> None:
    """Scores can be re-derived from stored artifacts without re-scanning."""
    scan_id, website_ids = seed_session(db, ["shop.example"])
    website_id = website_ids["shop.example"]

    ScanQueueRunner(
        db, StubScanner({"shop.example": meta_pixel_outcome("shop.example")}), engine
    ).run_scan_session(scan_id)

    results = ScanResultRepository(db)
    # Simulate a pre-scoring (Phase 2-era) result: wipe the derived scores,
    # leaving the stored artifacts intact.
    original = results.get_for_website_in_scan(website_id, scan_id)
    results.update_scores(original.id, None, None, None, None)
    assert results.get_for_website_in_scan(website_id, scan_id).prospect_score is None

    # Backfill uses a scanner that would RAISE if called -- proving no rescan.
    class ExplodingScanner:
        def scan_domains(self, domains):  # noqa: ANN001
            raise AssertionError("backfill must not re-scan")

    runner = ScanQueueRunner(db, ExplodingScanner(), engine)
    rescored = runner.rescore_from_artifacts(scan_id)

    assert rescored == 1
    restored = results.get_for_website_in_scan(website_id, scan_id)
    assert restored.prospect_score is not None
    assert restored.classification in ("Hot", "Warm", "Cold")
    assert restored.confidence_level in ("High", "Medium", "Low")
    # Detections were re-derived from artifacts too.
    platforms = {
        d.platform for d in DetectionRepository(db).list_by_website_and_scan(website_id, scan_id)
    }
    assert "Meta Pixel" in platforms
