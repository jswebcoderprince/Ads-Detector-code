"""Results endpoints (FR-011 listing, FR-012 filtering)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from src.api.deps import get_db
from src.api.schemas import FilterRequest, envelope
from src.database.connection import Database
from src.services.result_query import ResultFilter, ResultQueryService

router = APIRouter(prefix="/api", tags=["results"])


def _page_payload(service: ResultQueryService, result_filter: ResultFilter) -> dict:
    page = service.query(result_filter)
    return {
        "results": [row.to_dict() for row in page.rows],
        "total": page.total,
        "page": page.page,
        "page_size": page.page_size,
        "total_pages": page.total_pages,
    }


@router.get("/results")
def list_results(
    scan_id: int = Query(..., description="Scan whose results to list"),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    sort: str | None = Query(None),
    search: str | None = Query(None),
    db: Database = Depends(get_db),
) -> dict:
    """List a scan's results (paginated). Simple GET for the common case."""
    service = ResultQueryService(db)
    result_filter = ResultFilter(
        scan_id=scan_id, page=page, page_size=limit, sort=sort, search=search
    )
    return envelope(_page_payload(service, result_filter), "Results loaded")


@router.post("/results/filter")
def filter_results(body: FilterRequest, db: Database = Depends(get_db)) -> dict:
    """Apply combinable filters (FR-012). Returns the page and match count."""
    service = ResultQueryService(db)
    result_filter = ResultFilter(
        scan_id=body.scan_id,
        search=body.search,
        ads_detected=body.ads_detected,
        confidence_levels=body.confidence_levels,
        min_prospect_score=body.min_prospect_score,
        max_prospect_score=body.max_prospect_score,
        platforms=body.platforms,
        tag_ids=body.tag_ids,
        starred=body.starred,
        sort=body.sort,
        page=body.page,
        page_size=body.page_size,
    )
    payload = _page_payload(service, result_filter)
    payload["matching_results"] = payload["total"]  # FR-012 filter counter
    return envelope(payload, "Filter applied")
