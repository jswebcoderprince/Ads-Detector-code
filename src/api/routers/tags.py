"""Tags CRUD + assignment endpoints (FR-015).

Like notes, tag names are stored/returned as data with bound-parameter SQL,
and rendered with autoescaping at the template layer.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_db
from src.api.schemas import TagAssignRequest, TagCreateRequest, envelope
from src.database.connection import Database
from src.database.repository import RepositoryError, TagRepository, WebsiteRepository

router = APIRouter(prefix="/api", tags=["tags"])


def _require_website(db: Database, website_id: int) -> None:
    if WebsiteRepository(db).get_by_id(website_id) is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")


@router.get("/tags")
def list_tags(db: Database = Depends(get_db)) -> dict:
    tags = [t.to_dict() for t in TagRepository(db).list_all()]
    return envelope(tags, "Tags loaded")


@router.post("/tags", status_code=201)
def create_tag(body: TagCreateRequest, db: Database = Depends(get_db)) -> dict:
    try:
        tag = TagRepository(db).create(tag_name=body.tag_name)
    except RepositoryError as exc:
        # Duplicate tag name (the tags.tag_name UNIQUE constraint).
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return envelope(tag.to_dict(), "Tag created")


@router.delete("/tags/{tag_id}")
def delete_tag(tag_id: int, db: Database = Depends(get_db)) -> dict:
    repo = TagRepository(db)
    if repo.get_by_id(tag_id) is None:
        raise HTTPException(status_code=404, detail=f"Tag {tag_id} not found.")
    repo.delete(tag_id)
    return envelope(None, "Tag deleted")


@router.get("/websites/{website_id}/tags")
def list_website_tags(website_id: int, db: Database = Depends(get_db)) -> dict:
    _require_website(db, website_id)
    tags = [t.to_dict() for t in TagRepository(db).list_for_website(website_id)]
    return envelope(tags, "Tags loaded")


@router.post("/websites/{website_id}/tags")
def assign_tag(website_id: int, body: TagAssignRequest, db: Database = Depends(get_db)) -> dict:
    _require_website(db, website_id)
    repo = TagRepository(db)
    if repo.get_by_id(body.tag_id) is None:
        raise HTTPException(status_code=404, detail=f"Tag {body.tag_id} not found.")
    repo.assign_to_website(website_id, body.tag_id)  # idempotent (INSERT OR IGNORE)
    tags = [t.to_dict() for t in repo.list_for_website(website_id)]
    return envelope(tags, "Tag assigned")


@router.delete("/websites/{website_id}/tags/{tag_id}")
def remove_tag(website_id: int, tag_id: int, db: Database = Depends(get_db)) -> dict:
    _require_website(db, website_id)
    repo = TagRepository(db)
    repo.remove_from_website(website_id, tag_id)
    tags = [t.to_dict() for t in repo.list_for_website(website_id)]
    return envelope(tags, "Tag removed")
