"""Assembles a website's full detail view (FR-011).

Shared by the JSON API (`GET /api/websites/{id}`) and the HTML domain-detail
page, so the two never drift and the assembly logic lives in one place rather
than being duplicated in a router and a template.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

from src.database.connection import Database
from src.database.models import Note, ScanResult, Tag, Website
from src.database.repository import (
    DetectionRepository,
    NoteRepository,
    ScanArtifactRepository,
    ScanResultRepository,
    TagRepository,
    WebsiteRepository,
)


@dataclass
class DetectionView:
    platform: str
    confidence: Optional[int]
    scan_id: Optional[int]
    evidence: list[dict[str, Any]]


@dataclass
class WebsiteDetail:
    website: Website
    latest_result: Optional[ScanResult]
    detections: list[DetectionView]
    notes: list[Note]
    tags: list[Tag]
    # Raw captured signals for the latest scan (FR-011 detail: scripts /
    # network / cookies), or None if no artifacts were stored.
    artifact_summary: Optional[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "website": self.website.to_dict(),
            "latest_result": self.latest_result.to_dict() if self.latest_result else None,
            "detections": [
                {
                    "platform": d.platform,
                    "confidence": d.confidence,
                    "scan_id": d.scan_id,
                    "evidence": d.evidence,
                }
                for d in self.detections
            ],
            "notes": [n.to_dict() for n in self.notes],
            "tags": [t.to_dict() for t in self.tags],
            "artifact_summary": self.artifact_summary,
        }


def _parse_evidence(raw: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def assemble_website_detail(db: Database, website_id: int) -> Optional[WebsiteDetail]:
    """Return the full detail for a website, or None if it does not exist."""
    website = WebsiteRepository(db).get_by_id(website_id)
    if website is None:
        return None

    results = ScanResultRepository(db).list_by_website(website_id)
    latest = results[-1] if results else None

    detections = [
        DetectionView(
            platform=d.platform,
            confidence=d.confidence,
            scan_id=d.scan_id,
            evidence=_parse_evidence(d.evidence),
        )
        for d in DetectionRepository(db).list_by_website(website_id)
    ]

    notes = NoteRepository(db).list_by_website(website_id)
    tags = TagRepository(db).list_for_website(website_id)

    artifact_summary: Optional[dict[str, Any]] = None
    if latest is not None:
        artifact = ScanArtifactRepository(db).get_for_website_in_scan(latest.scan_id, website_id)
        if artifact is not None:
            # A count-only summary (not the raw megabytes of HTML) is what the
            # detail page shows; the full HTML stays in the database.
            artifact_summary = {
                "final_url": artifact.final_url,
                "status_code": artifact.status_code,
                "script_count": len(artifact.script_urls) + len(artifact.inline_scripts),
                "request_count": len(artifact.request_urls),
                "cookie_names": artifact.cookie_names,
                "script_urls": artifact.script_urls[:50],
                "request_urls": artifact.request_urls[:50],
            }

    return WebsiteDetail(
        website=website,
        latest_result=latest,
        detections=detections,
        notes=notes,
        tags=tags,
        artifact_summary=artifact_summary,
    )
