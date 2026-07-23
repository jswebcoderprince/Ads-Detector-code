"""Notes CRUD endpoints (FR-015).

Notes are stored and returned as plain data. User-supplied text is never
interpolated into SQL (repository uses bound parameters) and is returned
verbatim inside the JSON ``data`` envelope, where JSON encoding neutralizes
any markup -- so a note containing ``<script>`` is transported as literal
text, not executable HTML. The HTMX template layer additionally escapes it on
render (Jinja2 autoescape); see PHASE3_DECISIONS.md D-2.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_db
from src.api.schemas import NoteCreateRequest, NoteUpdateRequest, envelope
from src.database.connection import Database
from src.database.repository import NoteRepository, WebsiteRepository

router = APIRouter(prefix="/api", tags=["notes"])


@router.get("/websites/{website_id}/notes")
def list_notes(website_id: int, db: Database = Depends(get_db)) -> dict:
    if WebsiteRepository(db).get_by_id(website_id) is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    notes = [n.to_dict() for n in NoteRepository(db).list_by_website(website_id)]
    return envelope(notes, "Notes loaded")


@router.post("/websites/{website_id}/notes", status_code=201)
def create_note(website_id: int, body: NoteCreateRequest, db: Database = Depends(get_db)) -> dict:
    if WebsiteRepository(db).get_by_id(website_id) is None:
        raise HTTPException(status_code=404, detail=f"Website {website_id} not found.")
    note = NoteRepository(db).create(website_id=website_id, note_text=body.note_text)
    return envelope(note.to_dict(), "Note created")


@router.put("/notes/{note_id}")
def update_note(note_id: int, body: NoteUpdateRequest, db: Database = Depends(get_db)) -> dict:
    repo = NoteRepository(db)
    if repo.get_by_id(note_id) is None:
        raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
    note = repo.update(note_id, body.note_text)
    return envelope(note.to_dict(), "Note updated")


@router.delete("/notes/{note_id}")
def delete_note(note_id: int, db: Database = Depends(get_db)) -> dict:
    repo = NoteRepository(db)
    if repo.get_by_id(note_id) is None:
        raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
    repo.delete(note_id)
    return envelope(None, "Note deleted")
