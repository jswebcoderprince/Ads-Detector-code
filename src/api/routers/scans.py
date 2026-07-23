"""Scan lifecycle endpoints (FR-005): create, start, stop, progress."""

from __future__ import annotations

import os
import tempfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from src.api.deps import get_config, get_db, get_scan_launcher
from src.api.schemas import envelope
from src.core.config import Config
from src.csv_processor.exceptions import CSVProcessingError
from src.csv_processor.processor import CSVProcessor
from src.csv_processor.session_builder import build_scan_session
from src.database.connection import Database
from src.database.repository import ScanQueueRepository, ScanSessionRepository

router = APIRouter(prefix="/api/scans", tags=["scans"])


@router.post("")
async def create_scan(
    scan_name: str = Form(..., min_length=1, max_length=200),
    file: UploadFile = File(...),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict:
    """Create a scan session from an uploaded CSV of domains.

    Validation/normalization is delegated to the existing CSV Processing
    Engine; a validation failure returns a clear, non-technical message
    (FR-001, CSV_PROCESSING_ENGINE.md) rather than a stack trace.
    """
    contents = await file.read()

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".csv", mode="wb") as tmp:
            tmp.write(contents)
            tmp_path = tmp.name

        processor = CSVProcessor(
            max_file_size_mb=config.csv_max_file_size_mb, max_rows=config.csv_max_rows
        )
        try:
            result = processor.process(tmp_path)
        except CSVProcessingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        build = build_scan_session(db, result, scan_name=scan_name)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

    return envelope(
        {
            "scan_id": build.scan_session_id,
            "queued_websites": build.queued_website_count,
            "invalid_rows": len(result.invalid_records),
            "duplicates": result.duplicate_count,
        },
        "Scan created",
    )


def _require_scan(db: Database, scan_id: int):
    scan = ScanSessionRepository(db).get_by_id(scan_id)
    if scan is None:
        raise HTTPException(status_code=404, detail=f"Scan {scan_id} not found.")
    return scan


@router.post("/{scan_id}/start")
def start_scan(
    scan_id: int,
    db: Database = Depends(get_db),
    launcher=Depends(get_scan_launcher),
) -> dict:
    _require_scan(db, scan_id)
    if not launcher.start(scan_id):
        raise HTTPException(status_code=409, detail="Scan is already running.")
    return envelope({"scan_id": scan_id, "status": "processing"}, "Scan started")


@router.post("/{scan_id}/stop")
def stop_scan(
    scan_id: int,
    db: Database = Depends(get_db),
    launcher=Depends(get_scan_launcher),
) -> dict:
    _require_scan(db, scan_id)
    if not launcher.stop(scan_id):
        raise HTTPException(status_code=409, detail="Scan is not running.")
    return envelope({"scan_id": scan_id, "status": "stopping"}, "Scan stop requested")


@router.get("/{scan_id}/progress")
def scan_progress(scan_id: int, db: Database = Depends(get_db)) -> dict:
    """Progress for the scan-progress poll (FR-005 §Progress Calculation)."""
    scan = _require_scan(db, scan_id)
    counts = ScanQueueRepository(db).count_by_status(scan_id)

    total = sum(counts.values())
    completed = counts.get("completed", 0)
    failed = counts.get("failed", 0)
    blocked = counts.get("blocked", 0)
    pending = counts.get("pending", 0)
    processing = counts.get("processing", 0)
    done = completed + failed + blocked
    percent = round((done / total) * 100) if total else 0

    return envelope(
        {
            "scan_id": scan_id,
            "status": scan.status,
            "total": total,
            "completed": completed,
            "failed": failed,
            "blocked": blocked,
            "pending": pending,
            "processing": processing,
            "remaining": pending + processing,
            "percent_complete": percent,
        },
        "Progress loaded",
    )
