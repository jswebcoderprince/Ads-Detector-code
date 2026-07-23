"""Dashboard endpoint (FR-010)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from src.api.deps import get_db
from src.api.schemas import envelope
from src.database.connection import Database
from src.services.dashboard import DashboardService

router = APIRouter(prefix="/api", tags=["dashboard"])


@router.get("/dashboard")
def get_dashboard(db: Database = Depends(get_db)) -> dict:
    data = DashboardService(db).summary()
    active = DashboardService(db).active_scan()
    payload = data.to_dict()
    payload["active_scan"] = active.to_dict() if active else None
    return envelope(payload, "Dashboard loaded")
