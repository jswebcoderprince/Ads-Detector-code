"""Database backup endpoints (FR-009 AC-006)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_config, get_db
from src.api.schemas import envelope
from src.core.config import Config
from src.database.connection import Database
from src.services.backup import BackupError, BackupService

router = APIRouter(prefix="/api", tags=["backup"])


def _service(db: Database, config: Config) -> BackupService:
    return BackupService(db.database_path, config.database_backup_dir)


@router.post("/backup")
def create_backup(db: Database = Depends(get_db), config: Config = Depends(get_config)) -> dict:
    """Create a consistent database backup (VACUUM INTO) in the configured dir."""
    try:
        result = _service(db, config).create_backup()
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return envelope(result.to_dict(), "Backup created")


@router.get("/backups")
def list_backups(db: Database = Depends(get_db), config: Config = Depends(get_config)) -> dict:
    """List existing backup files (newest first)."""
    items = [b.to_dict() for b in _service(db, config).list_backups()]
    return envelope(items, "Backups loaded")
