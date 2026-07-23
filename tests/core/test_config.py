"""Tests for configuration loading and validation.

Covers the Phase-2 additions: confidence-threshold validation and the
optional HTTP-fallback flag. A bad threshold must fail at startup (config
load), not mid-scan.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.config import ConfigError, load_config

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
DETECTION_CONFIDENCE_HIGH_THRESHOLD: {high}
DETECTION_CONFIDENCE_MEDIUM_THRESHOLD: {medium}
CSV_MAX_FILE_SIZE_MB: 25
CSV_MAX_ROWS: 100000
EXPORT_MAX_ROWS: 100000
EXPORT_OUTPUT_DIR: data/exports
{extra}
"""


def write_config(tmp_path: Path, high=80, medium=50, extra="") -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(BASE_YAML.format(high=high, medium=medium, extra=extra), encoding="utf-8")
    return path


def load(tmp_path: Path, **kwargs):
    return load_config(default_path=write_config(tmp_path, **kwargs), env_path=tmp_path / ".env")


def test_valid_thresholds_load(tmp_path: Path) -> None:
    config = load(tmp_path)
    assert config.detection_confidence_high_threshold == 80
    assert config.detection_confidence_medium_threshold == 50


@pytest.mark.parametrize(
    "high,medium",
    [(50, 80), (50, 50), (101, 60), (80, 0)],
)
def test_invalid_thresholds_rejected(tmp_path: Path, high: int, medium: int) -> None:
    with pytest.raises(ConfigError, match="thresholds"):
        load(tmp_path, high=high, medium=medium)


def test_http_fallback_defaults_true_when_absent(tmp_path: Path) -> None:
    config = load(tmp_path)  # key not present in BASE_YAML
    assert config.scanner_allow_http_fallback is True


@pytest.mark.parametrize(
    "value,expected",
    [("true", True), ("false", False), ("yes", True), ("no", False), ("0", False)],
)
def test_http_fallback_parses_string_forms(tmp_path: Path, value: str, expected: bool) -> None:
    config = load(tmp_path, extra=f"SCANNER_ALLOW_HTTP_FALLBACK: {value}")
    assert config.scanner_allow_http_fallback is expected
