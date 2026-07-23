"""Scan queue orchestration (FR-005), joining scan -> detect -> score -> store.

Implements the end-to-end pipeline from docs/SYSTEM_ARCHITECTURE.md
Section 13 ("Data Flow Architecture"), picking up where the CSV Processing
Engine's ``build_scan_session`` left off:

    scan_queue -> Scanner Engine -> Detection Engine -> Confidence Scoring
               -> Database -> scan session counters

Design notes
------------
Domains are processed in batches rather than all at once. A 10,000-domain
scan should not hold 10,000 results in memory before writing anything, and
docs/SYSTEM_ARCHITECTURE.md Section 14 requires that progress be trackable
and failed scans resumable -- both need results committed as the run
proceeds, not at the end.

Queue items move pending -> processing -> completed/failed, matching the
status values in docs/DATABASE_DESIGN.md Section 7. Because status is
persisted per item, an interrupted run resumes by simply calling
``run_scan_session`` again: already-completed items are not re-scanned.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Sequence

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.detection.engine import DetectionEngine
from src.scanner.models import ScanOutcome
from src.scanner.scanner import WebsiteScanner
from src.utils.logger import get_logger, log_with_context

logger = get_logger("scanner")

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

DEFAULT_BATCH_SIZE = 25


@dataclass
class ScanSessionSummary:
    """Roll-up of one completed scan session."""

    scan_session_id: int
    total: int
    completed: int
    failed: int
    websites_with_ads: int
    total_detections: int

    def to_dict(self) -> dict[str, int]:
        return {
            "scan_session_id": self.scan_session_id,
            "total": self.total,
            "completed": self.completed,
            "failed": self.failed,
            "websites_with_ads": self.websites_with_ads,
            "total_detections": self.total_detections,
        }


class ScanQueueRunner:
    """Drives a scan session from queued domains to stored results."""

    def __init__(
        self,
        db: Database,
        scanner: WebsiteScanner,
        engine: DetectionEngine,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        self._db = db
        self._scanner = scanner
        self._engine = engine
        self._batch_size = max(1, batch_size)

        self._websites = WebsiteRepository(db)
        self._queue = ScanQueueRepository(db)
        self._sessions = ScanSessionRepository(db)
        self._results = ScanResultRepository(db)
        self._detections = DetectionRepository(db)

    def run_scan_session(self, scan_session_id: int) -> ScanSessionSummary:
        """Scan every pending queue item for a session and store the results.

        Safe to call again after an interruption: only items still marked
        ``pending`` are picked up.
        """
        session = self._sessions.get_by_id(scan_session_id)
        if session is None:
            raise ValueError(f"Scan session {scan_session_id} does not exist.")

        pending = [
            item
            for item in self._queue.list_by_scan(scan_session_id)
            if item.status == STATUS_PENDING
        ]

        log_with_context(
            logger,
            logging.INFO,
            "scan session started",
            scan_session_id=scan_session_id,
            pending_count=len(pending),
        )

        self._sessions.update_status(scan_session_id, status=STATUS_PROCESSING)

        completed = failed = websites_with_ads = total_detections = 0

        for start in range(0, len(pending), self._batch_size):
            batch = pending[start : start + self._batch_size]

            domains: list[str] = []
            queue_by_domain: dict[str, int] = {}
            website_by_domain: dict[str, int] = {}

            for item in batch:
                website = self._websites.get_by_id(item.website_id)
                if website is None:
                    # Referential integrity is enforced by foreign keys, so
                    # this means the website was deleted mid-run. Fail the
                    # item rather than aborting the session.
                    self._queue.update_status(item.id, STATUS_FAILED)  # type: ignore[arg-type]
                    failed += 1
                    continue

                domains.append(website.domain)
                queue_by_domain[website.domain] = item.id  # type: ignore[assignment]
                website_by_domain[website.domain] = website.id  # type: ignore[assignment]
                self._queue.update_status(item.id, STATUS_PROCESSING)  # type: ignore[arg-type]

            if not domains:
                continue

            outcomes = self._scanner.scan_domains(domains)

            for outcome in outcomes:
                queue_item_id = queue_by_domain.get(outcome.domain)
                website_id = website_by_domain.get(outcome.domain)
                if queue_item_id is None or website_id is None:
                    continue

                if not outcome.succeeded:
                    self._queue.update_status(queue_item_id, STATUS_FAILED)
                    failed += 1
                    continue

                detection_count, had_ads = self._persist_outcome(
                    scan_session_id=scan_session_id,
                    website_id=website_id,
                    outcome=outcome,
                )

                self._queue.update_status(queue_item_id, STATUS_COMPLETED)
                completed += 1
                total_detections += detection_count
                if had_ads:
                    websites_with_ads += 1

            self._sessions.update_status(
                scan_session_id,
                status=STATUS_PROCESSING,
                completed_domains=completed,
                failed_domains=failed,
            )

        self._sessions.update_status(
            scan_session_id,
            status=STATUS_COMPLETED,
            completed_domains=completed,
            failed_domains=failed,
        )

        summary = ScanSessionSummary(
            scan_session_id=scan_session_id,
            total=len(pending),
            completed=completed,
            failed=failed,
            websites_with_ads=websites_with_ads,
            total_detections=total_detections,
        )

        log_with_context(logger, logging.INFO, "scan session finished", **summary.to_dict())

        return summary

    def _persist_outcome(
        self, scan_session_id: int, website_id: int, outcome: ScanOutcome
    ) -> tuple[int, bool]:
        """Run detection on a successful scan and store results.

        Returns (detection_count, ads_detected).
        """
        assert outcome.artifacts is not None  # guaranteed by outcome.succeeded

        detections = self._engine.analyze(outcome.artifacts.signal_map(), domain=outcome.domain)

        # docs/CONFIDENCE_SCORING.md: scores "must be recalculated on every
        # scan; scores are not carried over from previous scans even for the
        # same domain". Clearing prior detections keeps a re-scan a true
        # replacement rather than an accumulation of stale platforms.
        self._detections.delete_by_website(website_id)

        for detection in detections:
            self._detections.create(
                website_id=website_id,
                platform=detection.platform,
                evidence=detection.evidence_json(),
                confidence=detection.confidence,
            )

        ads_detected = bool(detections)
        confidence_score = max((detection.confidence for detection in detections), default=None)

        self._results.create(
            website_id=website_id,
            scan_id=scan_session_id,
            ads_detected=ads_detected,
            confidence_score=confidence_score,
        )

        return len(detections), ads_detected


def build_runner(
    db: Database,
    ruleset_path: str,
    user_agent: str,
    timeout_seconds: int,
    max_concurrent_scans: int,
    high_threshold: Optional[int] = None,
    medium_threshold: Optional[int] = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> ScanQueueRunner:
    """Assemble a runner from configuration values.

    Kept as a module-level function rather than a class method so that
    callers wiring from ``Config`` do not need to know the construction
    order of the scanner and detection engine.
    """
    from src.detection.ruleset import load_ruleset
    from src.detection.scoring import ConfidenceThresholds

    thresholds = ConfidenceThresholds(
        **{
            key: value
            for key, value in (("high", high_threshold), ("medium", medium_threshold))
            if value is not None
        }
    )

    engine = DetectionEngine(load_ruleset(ruleset_path), thresholds=thresholds)
    scanner = WebsiteScanner(
        user_agent=user_agent,
        timeout_seconds=timeout_seconds,
        max_concurrent_scans=max_concurrent_scans,
    )

    return ScanQueueRunner(db=db, scanner=scanner, engine=engine, batch_size=batch_size)


def summarize(outcomes: Sequence[ScanOutcome]) -> dict[str, int]:
    """Count completed vs failed outcomes; used for progress reporting."""
    completed = sum(1 for outcome in outcomes if outcome.succeeded)
    return {"completed": completed, "failed": len(outcomes) - completed}
