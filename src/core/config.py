"""Centralized application configuration.

Loads configuration in order of precedence (highest to lowest), per
docs/CONFIGURATION.md:

    1. Environment variables
    2. Local .env file (developer overrides, not committed)
    3. config.default.yaml (checked-in defaults)

All other modules must read settings through the ``Config`` object returned
by :func:`load_config`, rather than reading environment variables directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    """Immutable, centralized application configuration."""

    app_env: str
    app_log_level: str

    # Server runtime binding (Phase 6 F1). Optional, with local-first defaults
    # (127.0.0.1:8000) so existing local behavior is unchanged; a container
    # sets APP_HOST=0.0.0.0 to publish the port.
    app_host: str
    app_port: int

    database_path: str
    database_backup_dir: str

    scanner_max_concurrent_scans: int
    scanner_timeout_seconds: int
    scanner_max_redirects: int
    scanner_user_agent: str
    scanner_allow_http_fallback: bool

    detection_ruleset_path: str
    detection_confidence_high_threshold: int
    detection_confidence_medium_threshold: int

    csv_max_file_size_mb: int
    csv_max_rows: int

    export_max_rows: int
    export_output_dir: str

    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    # Keys that were set by an environment variable or the .env file (the two
    # highest-precedence layers). The database-settings overlay (FR-017) must
    # never override these -- env/.env always win. Populated by load_config;
    # empty by default so directly-constructed Config objects behave as before.
    env_sourced_keys: frozenset[str] = field(default_factory=frozenset)

    def redacted(self) -> dict[str, Any]:
        """Return a dict of non-secret values, safe to display for debugging."""
        return {
            "app_env": self.app_env,
            "app_log_level": self.app_log_level,
            "app_host": self.app_host,
            "app_port": self.app_port,
            "database_path": self.database_path,
            "scanner_max_concurrent_scans": self.scanner_max_concurrent_scans,
            "scanner_timeout_seconds": self.scanner_timeout_seconds,
            "scanner_max_redirects": self.scanner_max_redirects,
            "csv_max_file_size_mb": self.csv_max_file_size_mb,
            "csv_max_rows": self.csv_max_rows,
            "export_max_rows": self.export_max_rows,
        }


_REQUIRED_KEYS = (
    "APP_ENV",
    "APP_LOG_LEVEL",
    "DATABASE_PATH",
    "DATABASE_BACKUP_DIR",
    "SCANNER_MAX_CONCURRENT_SCANS",
    "SCANNER_TIMEOUT_SECONDS",
    "SCANNER_MAX_REDIRECTS",
    "SCANNER_USER_AGENT",
    "DETECTION_RULESET_PATH",
    "DETECTION_CONFIDENCE_HIGH_THRESHOLD",
    "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD",
    "CSV_MAX_FILE_SIZE_MB",
    "CSV_MAX_ROWS",
    "EXPORT_MAX_ROWS",
    "EXPORT_OUTPUT_DIR",
)

# Optional keys (Phase 6 F1): read from .env / environment if present, but not
# required -- they fall back to safe local-first defaults, so existing configs
# and tests that omit them are unaffected.
_OPTIONAL_KEYS = (
    "APP_HOST",
    "APP_PORT",
)

_DEFAULT_APP_HOST = "127.0.0.1"
_DEFAULT_APP_PORT = 8000

_INT_KEYS = (
    "SCANNER_MAX_CONCURRENT_SCANS",
    "SCANNER_TIMEOUT_SECONDS",
    "SCANNER_MAX_REDIRECTS",
    "DETECTION_CONFIDENCE_HIGH_THRESHOLD",
    "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD",
    "CSV_MAX_FILE_SIZE_MB",
    "CSV_MAX_ROWS",
    "EXPORT_MAX_ROWS",
)


def _load_default_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    # Flatten nothing; default file is expected to use flat UPPER_SNAKE_CASE keys.
    return {str(k).upper(): v for k, v in data.items()}


def _load_dotenv(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return {k.upper(): v for k, v in dotenv_values(path).items() if v is not None}


def _load_environment_variables(keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: os.environ[key] for key in keys if key in os.environ}


def _coerce_int(key: str, value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Configuration key '{key}' must be an integer, got: {value!r}") from exc


def _coerce_bool(value: Any, default: bool) -> bool:
    """Interpret a config value as a boolean.

    Accepts real booleans (from YAML) and common string forms (from .env or
    environment variables, which are always strings). Absent/empty -> default.
    """
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_config(
    default_path: str | Path = "config.default.yaml",
    env_path: str | Path = ".env",
) -> Config:
    """Load and validate application configuration.

    Precedence (highest wins): environment variables > .env file >
    config.default.yaml.

    Raises:
        ConfigError: if a required key is missing after all layers are
            merged, or a value fails type coercion.
    """
    merged: dict[str, Any] = {}
    merged.update(_load_default_yaml(Path(default_path)))
    dotenv_layer = _load_dotenv(Path(env_path))
    env_layer = _load_environment_variables(_REQUIRED_KEYS + _OPTIONAL_KEYS)
    merged.update(dotenv_layer)
    merged.update(env_layer)

    # Record which keys came from the two authoritative layers (.env + real
    # environment). This does not change how values are merged -- precedence is
    # unchanged -- it only lets the settings overlay know what it must not
    # override. env/.env always win over database settings.
    env_sourced = frozenset(dotenv_layer) | frozenset(env_layer)

    missing = [key for key in _REQUIRED_KEYS if key not in merged or merged[key] in (None, "")]
    if missing:
        raise ConfigError("Missing required configuration keys: " + ", ".join(sorted(missing)))

    for key in _INT_KEYS:
        merged[key] = _coerce_int(key, merged[key])

    if merged["SCANNER_MAX_CONCURRENT_SCANS"] <= 0:
        raise ConfigError("SCANNER_MAX_CONCURRENT_SCANS must be a positive integer")
    if merged["SCANNER_TIMEOUT_SECONDS"] <= 0:
        raise ConfigError("SCANNER_TIMEOUT_SECONDS must be a positive integer")
    if merged["CSV_MAX_FILE_SIZE_MB"] <= 0:
        raise ConfigError("CSV_MAX_FILE_SIZE_MB must be a positive integer")

    # docs/CONFIDENCE_SCORING.md requires High/Medium/Low boundaries to be
    # configurable without code changes. Validated here rather than at first
    # use so a bad threshold fails at startup, not mid-scan.
    high = merged["DETECTION_CONFIDENCE_HIGH_THRESHOLD"]
    medium = merged["DETECTION_CONFIDENCE_MEDIUM_THRESHOLD"]
    if not 1 <= medium < high <= 100:
        raise ConfigError(
            "Confidence thresholds must satisfy "
            "1 <= DETECTION_CONFIDENCE_MEDIUM_THRESHOLD < "
            f"DETECTION_CONFIDENCE_HIGH_THRESHOLD <= 100; got medium={medium}, high={high}"
        )

    # Optional server-runtime keys with local-first defaults (Phase 6 F1).
    app_host = str(merged.get("APP_HOST") or _DEFAULT_APP_HOST)
    app_port_raw = merged.get("APP_PORT")
    app_port = (
        _coerce_int("APP_PORT", app_port_raw)
        if app_port_raw not in (None, "")
        else _DEFAULT_APP_PORT
    )
    if not 1 <= app_port <= 65535:
        raise ConfigError(f"APP_PORT must be between 1 and 65535; got {app_port}")

    return Config(
        app_env=str(merged["APP_ENV"]),
        app_log_level=str(merged["APP_LOG_LEVEL"]).upper(),
        app_host=app_host,
        app_port=app_port,
        database_path=str(merged["DATABASE_PATH"]),
        database_backup_dir=str(merged["DATABASE_BACKUP_DIR"]),
        scanner_max_concurrent_scans=merged["SCANNER_MAX_CONCURRENT_SCANS"],
        scanner_timeout_seconds=merged["SCANNER_TIMEOUT_SECONDS"],
        scanner_max_redirects=merged["SCANNER_MAX_REDIRECTS"],
        scanner_user_agent=str(merged["SCANNER_USER_AGENT"]),
        scanner_allow_http_fallback=_coerce_bool(
            merged.get("SCANNER_ALLOW_HTTP_FALLBACK"), default=True
        ),
        detection_ruleset_path=str(merged["DETECTION_RULESET_PATH"]),
        detection_confidence_high_threshold=high,
        detection_confidence_medium_threshold=medium,
        csv_max_file_size_mb=merged["CSV_MAX_FILE_SIZE_MB"],
        csv_max_rows=merged["CSV_MAX_ROWS"],
        export_max_rows=merged["EXPORT_MAX_ROWS"],
        export_output_dir=str(merged["EXPORT_OUTPUT_DIR"]),
        raw=merged,
        env_sourced_keys=env_sourced,
    )
