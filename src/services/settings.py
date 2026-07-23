"""Application settings service (FR-017).

Overlays user-configurable settings (stored in the ``settings`` table) on top
of the file/env ``Config``, with this exact precedence:

    environment variable  >  .env  >  database settings  >  config default

The database overlay is applied *only* to a small allow-list of operational
tuning values (scan timeout, concurrency, confidence thresholds -- the very
examples FR-017 gives). It can never override:

  - a value that came from an environment variable or .env (env/.env always
    win -- see ``Config.env_sourced_keys``), or
  - any security-sensitive or structural key. Filesystem paths
    (DATABASE_PATH, DETECTION_RULESET_PATH, EXPORT_OUTPUT_DIR, ...), deployment
    identity (APP_ENV, APP_LOG_LEVEL, SCANNER_USER_AGENT), and resource/DoS
    limits (CSV_MAX_*, EXPORT_MAX_ROWS) are deliberately NOT overridable from
    the database. Allowing a runtime store to rewrite a filesystem path or a
    resource cap would be a privilege-escalation / path-traversal / DoS risk;
    those remain controlled only by the deployment (file/env). This exclusion
    is intentional and documented here per the security requirement.

``load_config`` is unchanged: the base precedence (env > .env > yaml) and all
existing environment-variable behavior are preserved. This service adds the
database layer strictly *between* .env and the yaml default.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from src.core.config import Config
from src.database.connection import Database
from src.database.repository import SettingRepository


class SettingValidationError(Exception):
    """Raised when a proposed setting value or key is invalid or not allowed."""


@dataclass(frozen=True)
class SettingSpec:
    key: str  # config key (UPPER_SNAKE_CASE), also the settings-table name
    attr: str  # the Config attribute this key maps to
    label: str  # human label for the UI
    minimum: int
    maximum: Optional[int]  # None = no upper bound


# The ONLY database-overridable settings. Anything not listed here is, by
# omission, not overridable from the database (see module docstring).
OVERRIDABLE: dict[str, SettingSpec] = {
    "SCANNER_TIMEOUT_SECONDS": SettingSpec(
        "SCANNER_TIMEOUT_SECONDS", "scanner_timeout_seconds", "Scan timeout (seconds)", 1, 600
    ),
    "SCANNER_MAX_CONCURRENT_SCANS": SettingSpec(
        "SCANNER_MAX_CONCURRENT_SCANS", "scanner_max_concurrent_scans", "Concurrent scans", 1, 50
    ),
    "DETECTION_CONFIDENCE_HIGH_THRESHOLD": SettingSpec(
        "DETECTION_CONFIDENCE_HIGH_THRESHOLD",
        "detection_confidence_high_threshold",
        "High confidence threshold",
        1,
        100,
    ),
    "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD": SettingSpec(
        "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD",
        "detection_confidence_medium_threshold",
        "Medium confidence threshold",
        1,
        100,
    ),
}


class SettingsService:
    def __init__(self, db: Database) -> None:
        self._repo = SettingRepository(db)

    # --- Effective values (precedence resolution) ---------------------------

    def effective_int(self, config: Config, key: str) -> int:
        """Resolve a setting to its effective integer value by precedence.

        env / .env  ->  database  ->  config default.
        """
        spec = self._require_spec(key)
        default = getattr(config, spec.attr)

        # 1) env / .env always win -- the database never overrides them.
        if key in config.env_sourced_keys:
            return default

        # 2) database overrides the default, if present and still valid.
        stored = self._repo.get(key)
        if stored is not None:
            try:
                value = int(stored)
                self._check_bounds(spec, value)
                return value
            except (ValueError, SettingValidationError):
                # A stored value that is somehow invalid must not break a scan;
                # fall back to the trusted config default.
                return default

        # 3) config default (yaml).
        return default

    def effective_scan_params(self, config: Config) -> dict[str, int]:
        """The overlaid scanner/detection values the launcher builds a run from."""
        return {
            "timeout_seconds": self.effective_int(config, "SCANNER_TIMEOUT_SECONDS"),
            "max_concurrent_scans": self.effective_int(config, "SCANNER_MAX_CONCURRENT_SCANS"),
            "high_threshold": self.effective_int(config, "DETECTION_CONFIDENCE_HIGH_THRESHOLD"),
            "medium_threshold": self.effective_int(config, "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD"),
        }

    def _source(self, config: Config, key: str) -> str:
        if key in config.env_sourced_keys:
            return "environment"
        if self._repo.get(key) is not None:
            return "database"
        return "default"

    def list_settings(self, config: Config) -> list[dict[str, Any]]:
        """Every overridable setting with its effective value, default, and source."""
        out: list[dict[str, Any]] = []
        for key, spec in OVERRIDABLE.items():
            source = self._source(config, key)
            out.append(
                {
                    "key": key,
                    "label": spec.label,
                    "value": self.effective_int(config, key),
                    "default": getattr(config, spec.attr),
                    "minimum": spec.minimum,
                    "maximum": spec.maximum,
                    "source": source,
                    # env/.env-locked settings are shown but not editable here.
                    "editable": source != "environment",
                }
            )
        return out

    # --- Writes -------------------------------------------------------------

    def set(self, config: Config, key: str, value: Any) -> int:
        """Validate and persist a single setting; returns the stored int value.

        Rejects unknown/non-overridable keys, env/.env-locked keys, and values
        that fail type or range validation (including threshold ordering).
        """
        spec = self._require_spec(key)

        if key in config.env_sourced_keys:
            raise SettingValidationError(
                f"'{key}' is controlled by an environment variable or .env and "
                "cannot be changed here."
            )

        try:
            coerced = int(value)
        except (TypeError, ValueError) as exc:
            raise SettingValidationError(f"'{key}' must be an integer, got: {value!r}") from exc

        self._check_bounds(spec, coerced)
        self._check_threshold_ordering(config, key, coerced)

        self._repo.set(key, str(coerced))
        return coerced

    # --- Validation helpers -------------------------------------------------

    @staticmethod
    def _require_spec(key: str) -> SettingSpec:
        spec = OVERRIDABLE.get(key)
        if spec is None:
            raise SettingValidationError(
                f"'{key}' is not a configurable setting. Only operational tuning "
                "values (scan timeout, concurrency, confidence thresholds) can be "
                "changed here; paths, limits, and identity are controlled by the "
                "deployment configuration."
            )
        return spec

    @staticmethod
    def _check_bounds(spec: SettingSpec, value: int) -> None:
        if value < spec.minimum or (spec.maximum is not None and value > spec.maximum):
            upper = spec.maximum if spec.maximum is not None else "∞"
            raise SettingValidationError(
                f"{spec.label} must be between {spec.minimum} and {upper}; got {value}."
            )

    def _check_threshold_ordering(self, config: Config, key: str, value: int) -> None:
        """Keep medium < high whichever threshold is being changed."""
        if key == "DETECTION_CONFIDENCE_HIGH_THRESHOLD":
            medium = self.effective_int(config, "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD")
            if value <= medium:
                raise SettingValidationError(
                    f"High confidence threshold ({value}) must be greater than the "
                    f"Medium threshold ({medium})."
                )
        elif key == "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD":
            high = self.effective_int(config, "DETECTION_CONFIDENCE_HIGH_THRESHOLD")
            if value >= high:
                raise SettingValidationError(
                    f"Medium confidence threshold ({value}) must be less than the "
                    f"High threshold ({high})."
                )


# Callable type kept for potential future non-int specs without churn.
_Validator = Callable[[int], None]
