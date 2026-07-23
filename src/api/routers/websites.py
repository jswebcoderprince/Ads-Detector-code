"""Website detail and star endpoints (FR-011 detail view, FR-014 star)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_db
from src.api.schemas import envelope
from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    NoteRepository,
    ScanResultRepository,
    StarRepository,
    TagRepository,
    WebsiteRepository,
)

router = APIRouter(prefix="/api/websites", tags=["websites"])


def _require_website(db: Database, website_id: int):
    website = WebsiteRepository(db).get_by_id(website_id)
    if website is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    return website


@router.get("/{website_id}")
def get_website(website_id: int, db: Database = Depends(get_db)) -> dict:
    """Full detail for one website (FR-011 detail view).

    Returns the domain, star state, its most recent scan result (with scores),
    every detection with parsed evidence, and the user's notes and tags.
    """
    website = _require_website(db, website_id)

    results = ScanResultRepository(db).list_by_website(website_id)
    latest = results[-1] if results else None

    detections = DetectionRepository(db).list_by_website(website_id)
    detection_payload = []
    for d in detections:
        try:
            evidence = json.loads(d.evidence)
        except (json.JSONDecodeError, TypeError):
            evidence = []
        detection_payload.append(
            {
                "platform": d.platform,
                "confidence": d.confidence,
                "scan_id": d.scan_id,
                "evidence": evidence,
            }
        )

    notes = [n.to_dict() for n in NoteRepository(db).list_by_website(website_id)]
    tags = [t.to_dict() for t in TagRepository(db).list_for_website(website_id)]

    payload = {
        "website": website.to_dict(),
        "latest_result": latest.to_dict() if latest else None,
        "detections": detection_payload,
        "notes": notes,
        "tags": tags,
    }
    return envelope(payload, "Website loaded")


@router.post("/{website_id}/star")
def star_website(website_id: int, db: Database = Depends(get_db)) -> dict:
    _require_website(db, website_id)
    website = StarRepository(db).star(website_id)
    return envelope(website.to_dict(), "Website starred")


@router.delete("/{website_id}/star")
def unstar_website(website_id: int, db: Database = Depends(get_db)) -> dict:
    _require_website(db, website_id)
    website = StarRepository(db).unstar(website_id)
    return envelope(website.to_dict(), "Website unstarred")
