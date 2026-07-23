"""Scan history service (FR-016).

Builds a per-domain timeline showing how a website's advertising footprint
changed across repeated scans: detected platforms, confidence, prospect score,
and classification, plus the deltas between consecutive scans.

No new storage. History is derived entirely from data Phase 2 already persists
(PHASE4_DECISIONS.md D4-4 and the dependency check):

  - multiple ``scan_results`` rows per website (one per scan) via
    ``ScanResultRepository.list_by_website``
  - the detections for each scan via
    ``DetectionRepository.list_by_website_and_scan``
  - scan name / date / status via ``ScanSessionRepository``

Entries are returned newest-first for display; each entry's ``change`` is
computed against the chronologically *previous* scan. The oldest entry is a
baseline with ``change = None``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)


@dataclass
class ScanHistoryChange:
    """What changed since the previous (older) scan."""

    added_platforms: list[str]
    removed_platforms: list[str]
    prospect_delta: Optional[int]
    classification_changed: bool
    previous_classification: Optional[str]
    confidence_level_changed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanHistoryEntry:
    scan_id: int
    scan_name: str
    scan_date: Optional[str]
    scan_status: str
    platforms: list[str]
    confidence_score: Optional[int]
    confidence_level: Optional[str]
    prospect_score: Optional[int]
    classification: Optional[str]
    change: Optional[ScanHistoryChange]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["change"] = self.change.to_dict() if self.change else None
        return data


@dataclass
class ScanHistory:
    website_id: int
    domain: str
    entries: list[ScanHistoryEntry]

    def to_dict(self) -> dict[str, Any]:
        return {
            "website_id": self.website_id,
            "domain": self.domain,
            "entries": [e.to_dict() for e in self.entries],
        }


class ScanHistoryService:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._websites = WebsiteRepository(db)
        self._results = ScanResultRepository(db)
        self._detections = DetectionRepository(db)
        self._sessions = ScanSessionRepository(db)

    def timeline(self, website_id: int) -> Optional[ScanHistory]:
        """Return the website's scan timeline, or None if it does not exist."""
        website = self._websites.get_by_id(website_id)
        if website is None:
            return None

        # Chronological (oldest first) so each change is computed against the
        # immediately preceding scan.
        results = self._results.list_by_website(website_id)

        entries: list[ScanHistoryEntry] = []
        prev: Optional[ScanHistoryEntry] = None

        for result in results:
            session = self._sessions.get_by_id(result.scan_id)
            platforms = sorted(
                {
                    d.platform
                    for d in self._detections.list_by_website_and_scan(website_id, result.scan_id)
                }
            )

            change: Optional[ScanHistoryChange] = None
            if prev is not None:
                change = self._diff(prev, platforms, result)

            entry = ScanHistoryEntry(
                scan_id=result.scan_id,
                scan_name=session.scan_name if session else "",
                scan_date=(session.created_at if session else result.created_at),
                scan_status=(session.status if session else ""),
                platforms=platforms,
                confidence_score=result.confidence_score,
                confidence_level=result.confidence_level,
                prospect_score=result.prospect_score,
                classification=result.classification,
                change=change,
            )
            entries.append(entry)
            prev = entry

        entries.reverse()  # newest first for display
        return ScanHistory(website_id=website_id, domain=website.domain, entries=entries)

    @staticmethod
    def _diff(prev: ScanHistoryEntry, platforms: list[str], result) -> ScanHistoryChange:
        prev_platforms = set(prev.platforms)
        now_platforms = set(platforms)

        prospect_delta: Optional[int] = None
        if result.prospect_score is not None and prev.prospect_score is not None:
            prospect_delta = result.prospect_score - prev.prospect_score

        return ScanHistoryChange(
            added_platforms=sorted(now_platforms - prev_platforms),
            removed_platforms=sorted(prev_platforms - now_platforms),
            prospect_delta=prospect_delta,
            classification_changed=result.classification != prev.classification,
            previous_classification=prev.classification,
            confidence_level_changed=result.confidence_level != prev.confidence_level,
        )
