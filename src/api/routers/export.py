"""Export endpoints (FR-013 Export System, FR-020 Download Results)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from src.api.deps import get_config, get_db
from src.api.schemas import FilterRequest, envelope
from src.core.config import Config
from src.database.connection import Database
from src.database.repository import ExportRepository
from src.services.export import ExportService

router = APIRouter(prefix="/api", tags=["export"])


def _csv_download(csv_text: str, filename: str) -> Response:
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/export")
def create_export(
    body: FilterRequest,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> Response:
    """Export the current filtered result set as a downloadable CSV (FR-013/020).

    Reuses the same filter the results view uses (``body.to_result_filter``),
    so the export matches what the user sees. The response is the file itself
    (not the JSON envelope), and the export is recorded in the exports table.
    """
    result_filter = body.to_result_filter()
    result = ExportService(db, max_rows=config.export_max_rows).export_csv(result_filter)
    return _csv_download(result.csv_text, result.filename)


@router.get("/exports")
def list_exports(db: Database = Depends(get_db)) -> dict:
    """Export history (most recent first)."""
    items = [e.to_dict() for e in ExportRepository(db).list_all()]
    return envelope(items, "Exports loaded")
