"""Scan queue orchestration (FR-005), joining scan -> detect -> score -> store.

Implements the end-to-end pipeline from docs/SYSTEM_ARCHITECTURE.md
Section 13 ("Data Flow Architecture"), picking up where the CSV Processing
Engine's ``build_scan_session`` left off:

    scan_queue -> Scanner Engine -> Detection Engine -> Confidence Scoring
               -> Database (artifacts + detections + results) -> session counters

Design notes
------------
Domains are pulled from the queue a page at a time (``list_pending_by_scan``)
rather than loaded all at once, so a 100,000-domain scan does not materialize
its whole queue in memory before scanning starts (FR-005 "Prevent memory
overflow"; DATABASE_DESIGN.md Section 14).

Resume safety. Queue items move pending -> processing -> completed / failed /
blocked. A run:
  1. First reclaims any items stranded in 'processing' by an earlier
     interrupted run, returning them to 'pending' (D1). Without this, an item
     interrupted mid-scan is never picked up again and the domain is silently
     dropped.
  2. Derives its progress counters from the queue table, not from an
     in-memory tally (D2). A tally resets to zero on each resumed run and so
     undercounts work completed by earlier runs.

Raw artifacts are persisted before detection runs (A1), so improved rules can
be re-applied later without re-scanning. Detections are attributed to the
scan via ``scan_id`` and never delete another scan's rows (A2), which is what
makes FR-016 scan-history comparison possible.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional, Sequence

if TYPE_CHECKING:  # typing only -- avoids a scanner -> services import cycle
    from src.services.notifications import NotificationService

from src.database.connection import Database
from src.database.models import ScanArtifact
from src.database.repository import (
    DetectionRepository,
    ScanArtifactRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.detection.engine import DetectionEngine
from src.scanner.models import STATUS_BLOCKED, STATUS_COMPLETED, ScanArtifacts, ScanOutcome
from src.scanner.scanner import WebsiteScanner
from src.scoring.prospect import score_prospect
from src.utils.logger import get_logger, log_with_context

logger = get_logger("scanner")

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_FAILED = "failed"

DEFAULT_BATCH_SIZE = 25


@dataclass
class _ResultScores:
    """The four score fields stored on a completed scan_result."""

    confidence_score: Optional[int]
    confidence_level: Optional[str]
    prospect_score: Optional[int]
    classification: Optional[str]


@dataclass
class ScanSessionSummary:
    """Roll-up of one scan session, derived from the database.

    Because every field is computed from persisted state rather than an
    in-run counter, the summary is correct whether the scan ran in one pass
    or across several resumed runs.
    """

    scan_session_id: int
    total: int
    completed: int
    failed: int
    blocked: int
    websites_with_ads: int
    total_detections: int

    def to_dict(self) -> dict[str, int]:
        return {
            "scan_session_id": self.scan_session_id,
            "total": self.total,
            "completed": self.completed,
            "failed": self.failed,
            "blocked": self.blocked,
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
        notifier: Optional["NotificationService"] = None,
    ) -> None:
        self._db = db
        self._scanner = scanner
        self._engine = engine
        self._batch_size = max(1, batch_size)
        # Optional: emits a completion/failure notification when a run finishes.
        # None (the default) disables notifications, so existing runner tests
        # and the fake launcher are unaffected.
        self._notifier = notifier

        self._websites = WebsiteRepository(db)
        self._queue = ScanQueueRepository(db)
        self._sessions = ScanSessionRepository(db)
        self._results = ScanResultRepository(db)
        self._detections = DetectionRepository(db)
        self._artifacts = ScanArtifactRepository(db)

    def run_scan_session(
        self,
        scan_session_id: int,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> ScanSessionSummary:
        """Scan every pending queue item for a session and store the results.

        Safe to call again after an interruption: items stranded in
        'processing' are reclaimed, and already-terminal items are skipped.

        ``should_cancel`` is an optional predicate checked at each batch
        boundary (FR-005 cancel support). When it returns True the run stops
        cleanly between batches -- never mid-write -- leaving completed work
        persisted, remaining items still 'pending' (so the scan can be
        resumed), and the session marked 'cancelled'.
        """
        session = self._sessions.get_by_id(scan_session_id)
        if session is None:
            raise ValueError(f"Scan session {scan_session_id} does not exist.")

        reclaimed = self._queue.reclaim_processing(scan_session_id)

        log_with_context(
            logger,
            logging.INFO,
            "scan session started",
            scan_session_id=scan_session_id,
            reclaimed_count=reclaimed,
        )

        self._sessions.update_status(scan_session_id, status=STATUS_PROCESSING)

        # Pull pending items a page at a time. Each processed item leaves the
        # 'pending' set (it becomes completed/failed/blocked), so a fresh
        # limit-N fetch at offset 0 always returns the next unscanned page,
        # and the loop ends when none remain.
        cancelled = False
        while True:
            if should_cancel is not None and should_cancel():
                cancelled = True
                break

            batch = self._queue.list_pending_by_scan(scan_session_id, limit=self._batch_size)
            if not batch:
                break

            self._process_batch(scan_session_id, batch)
            self._persist_session_progress(scan_session_id, final=False)

        if cancelled:
            self._sessions.update_status(scan_session_id, status="cancelled")
            log_with_context(
                logger,
                logging.INFO,
                "scan session cancelled",
                scan_session_id=scan_session_id,
            )
        else:
            self._persist_session_progress(scan_session_id, final=True)

        summary = self._build_summary(scan_session_id)
        log_with_context(logger, logging.INFO, "scan session finished", **summary.to_dict())

        # Notify only for genuinely finished scans (a cancelled run is not a
        # completion or a failure, so it produces no notification). Blocked
        # domains count as failures, matching the session's failed_domains.
        if not cancelled and self._notifier is not None:
            self._notifier.notify_scan_finished(
                session.scan_name,
                completed=summary.completed,
                failed=summary.failed + summary.blocked,
                total=summary.total,
            )

        return summary

    def _process_batch(self, scan_session_id: int, batch) -> None:
        """Scan and persist one batch of queue items."""
        # A single website can appear in more than one queue item (duplicate
        # queued domains). Map each domain to *all* its queue item ids so one
        # scan result is applied to every one of them -- otherwise the extra
        # items would be left stranded in 'processing' forever (D3).
        domains: list[str] = []
        queue_ids_by_domain: dict[str, list[int]] = {}
        website_id_by_domain: dict[str, int] = {}

        for item in batch:
            website = self._websites.get_by_id(item.website_id)
            if website is None:
                # FK integrity means the website was deleted mid-run. Fail the
                # item rather than aborting the whole session.
                self._queue.update_status(item.id, STATUS_FAILED)  # type: ignore[arg-type]
                continue

            if website.domain not in queue_ids_by_domain:
                domains.append(website.domain)
                queue_ids_by_domain[website.domain] = []
                website_id_by_domain[website.domain] = website.id  # type: ignore[assignment]

            queue_ids_by_domain[website.domain].append(item.id)  # type: ignore[arg-type]
            self._queue.update_status(item.id, STATUS_PROCESSING)  # type: ignore[arg-type]

        if not domains:
            return

        outcomes = self._scanner.scan_domains(domains)

        for outcome in outcomes:
            queue_ids = queue_ids_by_domain.get(outcome.domain, [])
            website_id = website_id_by_domain.get(outcome.domain)
            if not queue_ids or website_id is None:
                continue

            final_status = self._persist_outcome(
                scan_session_id=scan_session_id,
                website_id=website_id,
                outcome=outcome,
            )
            for queue_id in queue_ids:
                self._queue.update_status(queue_id, final_status)

    def _persist_outcome(self, scan_session_id: int, website_id: int, outcome: ScanOutcome) -> str:
        """Persist one scan outcome; return the queue status to record.

        Completed -> store artifacts, run detection, store detections and a
        result row. Blocked -> store a result row flagged with the reason but
        no detections, and never count it as a clean no-ads site (D4). Failed
        -> store a result row carrying the error so the user can see why.
        """
        # Blocked: a bot-block page must never be recorded as a genuine
        # "no advertising technology" result. It also is not a plain failure
        # to scan -- the site was reachable -- so it gets its own status.
        if outcome.status == STATUS_BLOCKED:
            if outcome.artifacts is not None:
                self._store_artifacts(scan_session_id, website_id, outcome)
            self._results.create(
                website_id=website_id,
                scan_id=scan_session_id,
                ads_detected=False,
                error_message=outcome.error_message,
                duration_ms=outcome.duration_ms,
            )
            return STATUS_BLOCKED

        if outcome.status != STATUS_COMPLETED or outcome.artifacts is None:
            # Failed scan: preserve the reason (FR-006 "Failed Scan Behavior").
            self._results.create(
                website_id=website_id,
                scan_id=scan_session_id,
                ads_detected=False,
                error_message=outcome.error_message or "Scan failed.",
                duration_ms=outcome.duration_ms,
            )
            return STATUS_FAILED

        # Completed: persist raw artifacts first (A1) so detection can be
        # re-run later against improved rules without re-scanning.
        self._store_artifacts(scan_session_id, website_id, outcome)

        detections = self._engine.analyze(outcome.artifacts.signal_map(), domain=outcome.domain)

        # Scope the replace to this scan only (A2): re-persisting the same
        # scan (e.g. a reclaimed, reprocessed item) is idempotent, while
        # earlier scans' detections are preserved for FR-016 history.
        self._detections.delete_by_website_and_scan(website_id, scan_session_id)
        for detection in detections:
            self._detections.create(
                website_id=website_id,
                scan_id=scan_session_id,
                platform=detection.platform,
                evidence=detection.evidence_json(),
                confidence=detection.confidence,
            )

        ads_detected = bool(detections)
        scores = self._score(detections)

        # Replace any prior result row for this (website, scan) so a reprocess
        # does not leave a duplicate.
        existing = self._results.get_for_website_in_scan(website_id, scan_session_id)
        if existing is not None:
            self._results.delete(existing.id)  # type: ignore[arg-type]
        self._results.create(
            website_id=website_id,
            scan_id=scan_session_id,
            ads_detected=ads_detected,
            confidence_score=scores.confidence_score,
            confidence_level=scores.confidence_level,
            prospect_score=scores.prospect_score,
            classification=scores.classification,
            duration_ms=outcome.duration_ms,
        )

        return STATUS_COMPLETED

    def _score(self, detections: list) -> "_ResultScores":
        """Derive the stored scores for a completed result from its detections.

        Every completed scan_result receives all four: confidence_score,
        confidence_level, prospect_score, and classification. A completed scan
        with no detections is a genuine Cold prospect (score 0), which is
        distinct from a failed/blocked scan that has no scores at all.
        """
        confidence_score = max((d.confidence for d in detections), default=None)
        confidence_level = (
            self._engine.label_for(confidence_score) if confidence_score is not None else None
        )
        prospect = score_prospect(detections)
        return _ResultScores(
            confidence_score=confidence_score,
            confidence_level=confidence_level,
            prospect_score=prospect.score,
            classification=prospect.classification,
        )

    def rescore_from_artifacts(self, scan_session_id: int) -> int:
        """Re-run detection and scoring from stored artifacts, without scanning.

        Enabled by artifact persistence (Phase 2 A1): every completed scan's
        raw signals are stored, so detection and prospect scoring can be
        re-derived after a rule or formula change -- or to backfill results
        that were persisted before scoring existed -- with no network access
        and no browser. Returns the number of results re-scored.

        Detections are rewritten (scoped to this scan) and the existing result
        row's score fields are updated in place; the raw ``ads_detected`` and
        timing fields are preserved.
        """
        website_ids = self._artifacts.website_ids_for_scan(scan_session_id)
        rescored = 0

        for website_id in website_ids:
            artifact = self._artifacts.get_for_website_in_scan(scan_session_id, website_id)
            if artifact is None:
                continue

            signals = ScanArtifacts(
                domain="",
                html=artifact.html,
                script_urls=artifact.script_urls,
                inline_scripts=artifact.inline_scripts,
                request_urls=artifact.request_urls,
                cookie_names=artifact.cookie_names,
                response_headers=artifact.response_headers,
            ).signal_map()

            detections = self._engine.analyze(signals)

            self._detections.delete_by_website_and_scan(website_id, scan_session_id)
            for detection in detections:
                self._detections.create(
                    website_id=website_id,
                    scan_id=scan_session_id,
                    platform=detection.platform,
                    evidence=detection.evidence_json(),
                    confidence=detection.confidence,
                )

            scores = self._score(detections)
            existing = self._results.get_for_website_in_scan(website_id, scan_session_id)
            if existing is not None:
                self._results.update_scores(
                    existing.id,  # type: ignore[arg-type]
                    confidence_score=scores.confidence_score,
                    confidence_level=scores.confidence_level,
                    prospect_score=scores.prospect_score,
                    classification=scores.classification,
                )
                rescored += 1

        log_with_context(
            logger,
            logging.INFO,
            "rescored from artifacts",
            scan_session_id=scan_session_id,
            rescored=rescored,
        )
        return rescored

    def _store_artifacts(self, scan_session_id: int, website_id: int, outcome: ScanOutcome) -> None:
        assert outcome.artifacts is not None
        art = outcome.artifacts
        self._artifacts.upsert(
            ScanArtifact(
                id=None,
                scan_id=scan_session_id,
                website_id=website_id,
                final_url=art.final_url,
                status_code=art.status_code,
                load_time_ms=art.load_time_ms,
                html=art.html,
                script_urls=art.script_urls,
                inline_scripts=art.inline_scripts,
                request_urls=art.request_urls,
                cookie_names=art.cookie_names,
                response_headers=art.response_headers,
            )
        )

    def _persist_session_progress(self, scan_session_id: int, final: bool) -> None:
        """Write DB-derived progress counters onto the scan session (D2)."""
        counts = self._queue.count_by_status(scan_session_id)
        completed = counts.get(STATUS_COMPLETED, 0)
        # The session table has no 'blocked' column; blocked domains are
        # neither successfully completed nor a clean failure. They are folded
        # into failed_domains so that completed + failed = work done, keeping
        # the FR-005 progress math (and remaining count) consistent. The
        # blocked total is still reported distinctly in the summary and stored
        # per item in scan_queue.
        failed = counts.get(STATUS_FAILED, 0) + counts.get(STATUS_BLOCKED, 0)

        self._sessions.update_status(
            scan_session_id,
            status=STATUS_COMPLETED if final else STATUS_PROCESSING,
            completed_domains=completed,
            failed_domains=failed,
        )

    def _build_summary(self, scan_session_id: int) -> ScanSessionSummary:
        counts = self._queue.count_by_status(scan_session_id)
        total = sum(counts.values())
        return ScanSessionSummary(
            scan_session_id=scan_session_id,
            total=total,
            completed=counts.get(STATUS_COMPLETED, 0),
            failed=counts.get(STATUS_FAILED, 0),
            blocked=counts.get(STATUS_BLOCKED, 0),
            websites_with_ads=self._results.count_with_ads(scan_session_id),
            total_detections=self._detections.count_by_scan(scan_session_id),
        )


def build_runner(
    db: Database,
    ruleset_path: str,
    user_agent: str,
    timeout_seconds: int,
    max_concurrent_scans: int,
    high_threshold: Optional[int] = None,
    medium_threshold: Optional[int] = None,
    allow_http_fallback: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> ScanQueueRunner:
    """Assemble a runner from configuration values.

    Kept as a module-level function rather than a class method so that
    callers wiring from ``Config`` do not need to know the construction
    order of the scanner and detection engine.
    """
    from src.detection.ruleset import load_ruleset
    from src.detection.scoring import ConfidenceThresholds
    from src.services.notifications import NotificationService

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
        allow_http_fallback=allow_http_fallback,
    )

    return ScanQueueRunner(
        db=db,
        scanner=scanner,
        engine=engine,
        batch_size=batch_size,
        notifier=NotificationService(db),
    )


def summarize(outcomes: Sequence[ScanOutcome]) -> dict[str, int]:
    """Count completed vs failed outcomes; used for ad-hoc progress reporting."""
    completed = sum(1 for outcome in outcomes if outcome.succeeded)
    return {"completed": completed, "failed": len(outcomes) - completed}
