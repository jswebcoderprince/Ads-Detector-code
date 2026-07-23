"""Settings endpoints (FR-017)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import get_config, get_db
from src.api.schemas import SettingUpdateRequest, envelope
from src.core.config import Config
from src.database.connection import Database
from src.services.settings import SettingsService, SettingValidationError

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
def get_settings(db: Database = Depends(get_db), config: Config = Depends(get_config)) -> dict:
    """List the overridable settings with effective value, default, and source."""
    return envelope(SettingsService(db).list_settings(config), "Settings loaded")


@router.put("")
def update_setting(
    body: SettingUpdateRequest,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict:
    """Update one overridable setting.

    Rejects unknown/non-overridable keys, env/.env-locked keys, and out-of-range
    values with a 400 carrying a clear message.
    """
    try:
        SettingsService(db).set(config, body.key, body.value)
    except SettingValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return envelope(SettingsService(db).list_settings(config), f"Updated {body.key}")
