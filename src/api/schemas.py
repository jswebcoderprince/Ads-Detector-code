"""Request/response schemas and the standard response envelope (FR API spec).

Every successful response is wrapped in ``{status, message, data}`` and every
error in ``{status, message, error_code}`` per API_SPECIFICATION.md Section 4.
The ``envelope`` / ``error_envelope`` helpers are the single place those
shapes are constructed, so all routers stay consistent.

Request bodies are validated by Pydantic models; FastAPI turns a validation
failure into a 422 that the app's exception handler re-wraps in the error
envelope, so clients always receive the documented shape.
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


def envelope(data: Any = None, message: str = "Operation completed") -> dict[str, Any]:
    return {"status": "success", "message": message, "data": data}


def error_envelope(message: str, error_code: str) -> dict[str, Any]:
    return {"status": "error", "message": message, "error_code": error_code}


# --- Results / filtering ----------------------------------------------------


class FilterRequest(BaseModel):
    """POST /api/results/filter body (FR-012 combinable filters)."""

    scan_id: int
    search: Optional[str] = None
    ads_detected: Optional[bool] = None
    confidence_levels: list[str] = Field(default_factory=list)
    min_prospect_score: Optional[int] = Field(default=None, ge=0, le=100)
    max_prospect_score: Optional[int] = Field(default=None, ge=0, le=100)
    platforms: list[str] = Field(default_factory=list)
    tag_ids: list[int] = Field(default_factory=list)
    starred: Optional[bool] = None
    statuses: list[str] = Field(default_factory=list)
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    sort: Optional[str] = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)

    def to_result_filter(self):
        """Map this request to a ``ResultFilter`` (one shared mapping for the
        results, filter, and export endpoints)."""
        from src.services.result_query import ResultFilter

        return ResultFilter(
            scan_id=self.scan_id,
            search=self.search,
            ads_detected=self.ads_detected,
            confidence_levels=self.confidence_levels,
            min_prospect_score=self.min_prospect_score,
            max_prospect_score=self.max_prospect_score,
            platforms=self.platforms,
            tag_ids=self.tag_ids,
            starred=self.starred,
            statuses=self.statuses,
            date_from=self.date_from,
            date_to=self.date_to,
            sort=self.sort,
            page=self.page,
            page_size=self.page_size,
        )


# --- Scans ------------------------------------------------------------------


class ScanCreateRequest(BaseModel):
    """POST /api/scans body when no file is uploaded (domains inline).

    A scan can be created either by uploading a CSV (multipart) or by passing
    a domain list directly; this models the latter.
    """

    scan_name: str = Field(min_length=1, max_length=200)
    domains: list[str] = Field(default_factory=list)


# --- Notes ------------------------------------------------------------------


class NoteCreateRequest(BaseModel):
    note_text: str = Field(min_length=1, max_length=5000)


class NoteUpdateRequest(BaseModel):
    note_text: str = Field(min_length=1, max_length=5000)


# --- Tags -------------------------------------------------------------------


class TagCreateRequest(BaseModel):
    tag_name: str = Field(min_length=1, max_length=100)


class TagAssignRequest(BaseModel):
    tag_id: int


# --- Settings ---------------------------------------------------------------


class SettingUpdateRequest(BaseModel):
    key: str = Field(min_length=1, max_length=100)
    value: int
