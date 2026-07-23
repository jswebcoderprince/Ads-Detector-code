"""Website detail and star endpoints (FR-011 detail view, FR-014 star)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_db
from src.api.schemas import envelope
from src.database.connection import Database
from src.database.repository import StarRepository, WebsiteRepository
from src.services.scan_history import ScanHistoryService
from src.services.website_detail import assemble_website_detail

router = APIRouter(prefix="/api/websites", tags=["websites"])


def _require_website(db: Database, website_id: int):
    website = WebsiteRepository(db).get_by_id(website_id)
    if website is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    return website


@router.get("/{website_id}")
def get_website(website_id: int, db: Database = Depends(get_db)) -> dict:
    """Full detail for one website (FR-011 detail view).

    Delegates assembly to ``assemble_website_detail`` (shared with the HTML
    domain-detail page) so the two representations never diverge.
    """
    detail = assemble_website_detail(db, website_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    return envelope(detail.to_dict(), "Website loaded")


@router.get("/{website_id}/history")
def get_website_history(website_id: int, db: Database = Depends(get_db)) -> dict:
    """A website's scan-over-scan timeline (FR-016).

    Derived from existing per-scan results and detections; no new storage.
    """
    history = ScanHistoryService(db).timeline(website_id)
    if history is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    return envelope(history.to_dict(), "History loaded")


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
