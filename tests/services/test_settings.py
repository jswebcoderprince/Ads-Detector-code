"""Tests for the settings service (FR-017).

Written before the implementation. The precedence must be exactly:

    environment variable  >  .env  >  database settings  >  config default

and the database must never override a value that came from env/.env, nor any
security-sensitive key (paths, limits, identity).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.config import load_config
from src.database.connection import Database
from src.database.repository import SettingRepository
from src.services.settings import SettingsService, SettingValidationError

BASE_YAML = """
APP_ENV: test
APP_LOG_LEVEL: INFO
DATABASE_PATH: data/test.db
DATABASE_BACKUP_DIR: data/backups
SCANNER_MAX_CONCURRENT_SCANS: 5
SCANNER_TIMEOUT_SECONDS: 30
SCANNER_MAX_REDIRECTS: 5
SCANNER_USER_AGENT: TestBot/1.0
DETECTION_RULESET_PATH: src/detection/rules
DETECTION_CONFIDENCE_HIGH_THRESHOLD: 80
DETECTION_CONFIDENCE_MEDIUM_THRESHOLD: 50
CSV_MAX_FILE_SIZE_MB: 25
CSV_MAX_ROWS: 100000
EXPORT_MAX_ROWS: 100000
EXPORT_OUTPUT_DIR: data/exports
{extra}
"""


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "settings.db"))
    database.initialize()
    return database


def make_config(tmp_path: Path, extra: str = ""):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(BASE_YAML.format(extra=extra), encoding="utf-8")
    return load_config(default_path=cfg_path, env_path=tmp_path / ".env")


# --- Persistence ------------------------------------------------------------


def test_set_persists_and_reads_back(db, tmp_path) -> None:
    config = make_config(tmp_path)
    svc = SettingsService(db)
    svc.set(config, "SCANNER_TIMEOUT_SECONDS", 45)
    assert SettingRepository(db).get("SCANNER_TIMEOUT_SECONDS") == "45"


# --- Precedence: DB overrides default ---------------------------------------


def test_db_setting_overrides_default(db, tmp_path) -> None:
    config = make_config(tmp_path)  # default timeout 30, not env-sourced
    svc = SettingsService(db)
    assert svc.effective_int(config, "SCANNER_TIMEOUT_SECONDS") == 30  # default
    svc.set(config, "SCANNER_TIMEOUT_SECONDS", 45)
    assert svc.effective_int(config, "SCANNER_TIMEOUT_SECONDS") == 45  # DB wins over default


# --- Precedence: config default fallback ------------------------------------


def test_falls_back_to_default_when_no_db_setting(db, tmp_path) -> None:
    config = make_config(tmp_path)
    assert SettingsService(db).effective_int(config, "SCANNER_MAX_CONCURRENT_SCANS") == 5


# --- Precedence: env/.env always win ----------------------------------------


def test_env_var_wins_over_database(db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SCANNER_TIMEOUT_SECONDS", "99")
    config = make_config(tmp_path)  # env layer sets timeout=99
    # Plant a database value directly (bypassing the write-guard) to prove that
    # even if a DB value exists, env still wins at read time.
    SettingRepository(db).set("SCANNER_TIMEOUT_SECONDS", "45")
    assert SettingsService(db).effective_int(config, "SCANNER_TIMEOUT_SECONDS") == 99


def test_dotenv_wins_over_database(db, tmp_path) -> None:
    (tmp_path / ".env").write_text("SCANNER_TIMEOUT_SECONDS=77\n", encoding="utf-8")
    config = make_config(tmp_path)
    SettingRepository(db).set("SCANNER_TIMEOUT_SECONDS", "45")  # DB value present...
    assert SettingsService(db).effective_int(config, "SCANNER_TIMEOUT_SECONDS") == 77  # env wins


def test_setting_env_locked_key_is_rejected(db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SCANNER_TIMEOUT_SECONDS", "99")
    config = make_config(tmp_path)
    with pytest.raises(SettingValidationError, match="environment"):
        SettingsService(db).set(config, "SCANNER_TIMEOUT_SECONDS", 45)


# --- Validation -------------------------------------------------------------


def test_unknown_key_rejected(db, tmp_path) -> None:
    config = make_config(tmp_path)
    with pytest.raises(SettingValidationError, match="not a configurable"):
        SettingsService(db).set(config, "DATABASE_PATH", "/etc/passwd")


def test_non_integer_rejected(db, tmp_path) -> None:
    config = make_config(tmp_path)
    with pytest.raises(SettingValidationError):
        SettingsService(db).set(config, "SCANNER_TIMEOUT_SECONDS", "abc")


@pytest.mark.parametrize("value", [0, -5])
def test_non_positive_rejected(db, tmp_path, value) -> None:
    config = make_config(tmp_path)
    with pytest.raises(SettingValidationError):
        SettingsService(db).set(config, "SCANNER_MAX_CONCURRENT_SCANS", value)


@pytest.mark.parametrize("value", [0, 101, 150])
def test_threshold_out_of_range_rejected(db, tmp_path, value) -> None:
    config = make_config(tmp_path)
    with pytest.raises(SettingValidationError):
        SettingsService(db).set(config, "DETECTION_CONFIDENCE_HIGH_THRESHOLD", value)


def test_threshold_ordering_enforced(db, tmp_path) -> None:
    """Medium must stay below High even when set independently."""
    config = make_config(tmp_path)  # high 80, medium 50
    svc = SettingsService(db)
    # Setting medium above high must be rejected.
    with pytest.raises(SettingValidationError, match="High"):
        svc.set(config, "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD", 85)


def test_security_sensitive_keys_not_overridable(db, tmp_path) -> None:
    config = make_config(tmp_path)
    svc = SettingsService(db)
    for key in ("DATABASE_PATH", "DETECTION_RULESET_PATH", "EXPORT_MAX_ROWS", "APP_LOG_LEVEL"):
        with pytest.raises(SettingValidationError):
            svc.set(config, key, "x")


# --- Listing / source reporting ---------------------------------------------


def test_list_reports_source_and_editability(db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SCANNER_MAX_CONCURRENT_SCANS", "8")
    config = make_config(tmp_path)
    svc = SettingsService(db)
    svc.set(config, "SCANNER_TIMEOUT_SECONDS", 45)

    listed = {s["key"]: s for s in svc.list_settings(config)}
    # DB-set, editable.
    assert listed["SCANNER_TIMEOUT_SECONDS"]["value"] == 45
    assert listed["SCANNER_TIMEOUT_SECONDS"]["source"] == "database"
    assert listed["SCANNER_TIMEOUT_SECONDS"]["editable"] is True
    # env-locked, not editable.
    assert listed["SCANNER_MAX_CONCURRENT_SCANS"]["value"] == 8
    assert listed["SCANNER_MAX_CONCURRENT_SCANS"]["source"] == "environment"
    assert listed["SCANNER_MAX_CONCURRENT_SCANS"]["editable"] is False
    # untouched -> default.
    assert listed["DETECTION_CONFIDENCE_HIGH_THRESHOLD"]["source"] == "default"


# --- Effective scan params (launcher overlay) -------------------------------


def test_effective_scan_params_apply_db_overlay(db, tmp_path) -> None:
    config = make_config(tmp_path)
    svc = SettingsService(db)
    svc.set(config, "SCANNER_TIMEOUT_SECONDS", 45)
    svc.set(config, "SCANNER_MAX_CONCURRENT_SCANS", 3)

    params = svc.effective_scan_params(config)
    assert params["timeout_seconds"] == 45
    assert params["max_concurrent_scans"] == 3
    assert params["high_threshold"] == 80  # untouched default
    assert params["medium_threshold"] == 50
