"""Hands off a completed ProcessingResult to the database.

Per docs/CSV_PROCESSING_ENGINE.md Section 14 ("Database Storage"), processed
data is stored to ``websites``, ``scan_sessions``, and ``scan_queue``.

Per docs/FR-001_UPLOAD_CSV.md ("Database Behavior"): nothing is persisted
until validation succeeds and the caller explicitly confirms -- this
function is only ever called after CSVProcessor.process() has already
returned a valid ProcessingResult, never during upload/preview.

Only ``ProcessingResult.clean_domains`` is ever written to the database.
Invalid records and duplicate counts are report-only and never touch
``websites`` or ``scan_queue``, keeping the strict separation required by
Section 12 of the same document.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.csv_processor.models import ProcessingResult
from src.database.connection import Database
from src.database.repository import (
    ScanQueueRepository,
    ScanSessionRepository,
    WebsiteRepository,
)
from src.utils.logger import get_logger, log_with_context
import logging

logger = get_logger("csv_processor")


@dataclass
class ScanSessionBuildResult:
    """Outcome of persisting a ProcessingResult as a scan session."""

    scan_session_id: int
    queued_website_count: int


def build_scan_session(
    db: Database, processing_result: ProcessingResult, scan_name: str
) -> ScanSessionBuildResult:
    """Create a scan session and populate the scan queue from clean domains.

    Websites already present in the database (by domain) are reused rather
    than duplicated, per docs/AI_IMPLEMENTATION_RULES.md Section 5
    ("Never store duplicate records").
    """
    website_repo = WebsiteRepository(db)
    scan_session_repo = ScanSessionRepository(db)
    scan_queue_repo = ScanQueueRepository(db)

    scan_session = scan_session_repo.create(
        scan_name=scan_name, total_domains=processing_result.valid_count
    )

    website_ids: list[int] = []
    for domain in processing_result.clean_domains:
        existing = website_repo.get_by_domain(domain)
        website = existing if existing is not None else website_repo.create(domain=domain)
        website_ids.append(website.id)  # type: ignore[arg-type]

    queued_count = scan_queue_repo.bulk_create(scan_session.id, website_ids)  # type: ignore[arg-type]

    log_with_context(
        logger,
        logging.INFO,
        "scan session created from csv upload",
        scan_session_id=scan_session.id,
        queued_website_count=queued_count,
    )

    return ScanSessionBuildResult(
        scan_session_id=scan_session.id,  # type: ignore[arg-type]
        queued_website_count=queued_count,
    )
