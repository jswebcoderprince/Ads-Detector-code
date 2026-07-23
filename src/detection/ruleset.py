"""Loading and validation of the detection ruleset.

Per docs/DETECTION_ENGINE.md Section 13 ("Detection Rule System") and
docs/TECH_STACK.md ("Detection Rules"), detection is configuration-driven:
rules live in YAML files under the directory named by
``Config.detection_ruleset_path``, not in code. Adding a platform is a data
change, not a code change.

Per docs/CONFIDENCE_SCORING.md ("Technical Considerations"), weights are
stored alongside the rules in versioned configuration rather than hardcoded
in the matching logic, so scoring can be recalibrated without touching
detection behaviour.

Validation is strict and fails the load rather than skipping bad rules: a
silently dropped rule would show up as a false negative during a scan, which
is far harder to notice than a startup error.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

import yaml

from src.detection.exceptions import InvalidRuleError, RulesetError
from src.detection.models import (
    MATCH_MODES,
    PATTERN_TYPES,
    DetectionRule,
    compile_rule_pattern,
)
from src.utils.logger import get_logger

logger = get_logger("detection")

_REQUIRED_FIELDS = ("id", "platform", "type", "pattern", "weight")


def _validate_raw_rule(raw: Any, source: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidRuleError(
            f"{source.name}: expected each rule to be a mapping, got {type(raw).__name__}."
        )

    missing = [key for key in _REQUIRED_FIELDS if key not in raw or raw[key] in (None, "")]
    if missing:
        raise InvalidRuleError(
            f"{source.name}: rule is missing required field(s): {', '.join(missing)}."
        )

    rule_id = str(raw["id"])

    pattern_type = str(raw["type"]).lower()
    if pattern_type not in PATTERN_TYPES:
        raise InvalidRuleError(
            f"Rule '{rule_id}' has unknown type '{pattern_type}'. "
            f"Expected one of: {', '.join(sorted(PATTERN_TYPES))}."
        )

    match_mode = str(raw.get("match", "substring")).lower()
    if match_mode not in MATCH_MODES:
        raise InvalidRuleError(
            f"Rule '{rule_id}' has unknown match mode '{match_mode}'. "
            f"Expected one of: {', '.join(sorted(MATCH_MODES))}."
        )

    try:
        weight = int(raw["weight"])
    except (TypeError, ValueError) as exc:
        raise InvalidRuleError(
            f"Rule '{rule_id}' has a non-integer weight: {raw['weight']!r}."
        ) from exc

    if not 1 <= weight <= 100:
        raise InvalidRuleError(
            f"Rule '{rule_id}' has weight {weight}; weights must be between 1 and 100."
        )

    return {
        "id": rule_id,
        "platform": str(raw["platform"]),
        "type": pattern_type,
        "pattern": str(raw["pattern"]),
        "weight": weight,
        "description": str(raw.get("description", "")),
        "match": match_mode,
    }


def _load_file(path: Path) -> list[DetectionRule]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            documents = yaml.safe_load(handle)
    except yaml.YAMLError as exc:
        raise RulesetError(f"Detection rule file '{path.name}' is not valid YAML: {exc}") from exc
    except OSError as exc:
        raise RulesetError(f"Unable to read detection rule file '{path}': {exc}") from exc

    if documents is None:
        return []

    if not isinstance(documents, list):
        raise RulesetError(f"Detection rule file '{path.name}' must contain a list of rules.")

    rules: list[DetectionRule] = []
    for raw in documents:
        fields = _validate_raw_rule(raw, path)
        rule = DetectionRule(**fields)
        rules.append(
            replace(
                rule,
                compiled=compile_rule_pattern(rule.id, rule.pattern, rule.match),
            )
        )
    return rules


def load_ruleset(ruleset_path: str | Path) -> list[DetectionRule]:
    """Load and validate every rule file in ``ruleset_path``.

    Args:
        ruleset_path: Directory containing ``*.yaml`` rule files.

    Returns:
        All rules across all files, in filename then file order.

    Raises:
        RulesetError: the directory is missing, contains no rule files, or a
            file is unreadable or structurally invalid.
        InvalidRuleError: an individual rule fails validation.
    """
    directory = Path(ruleset_path)

    if not directory.is_dir():
        raise RulesetError(
            f"Detection ruleset directory not found: '{directory}'. "
            "Check DETECTION_RULESET_PATH in your configuration."
        )

    rule_files = sorted(
        path
        for path in directory.iterdir()
        if path.suffix.lower() in (".yaml", ".yml") and path.is_file()
    )

    if not rule_files:
        raise RulesetError(
            f"No detection rule files (*.yaml) found in '{directory}'. "
            "Detection cannot run without rules."
        )

    rules: list[DetectionRule] = []
    for path in rule_files:
        rules.extend(_load_file(path))

    _assert_unique_ids(rules)

    logger.info(
        "detection ruleset loaded",
        extra={
            "context": {
                "rule_count": len(rules),
                "file_count": len(rule_files),
                "platform_count": len({rule.platform for rule in rules}),
            }
        },
    )

    return rules


def _assert_unique_ids(rules: Iterable[DetectionRule]) -> None:
    """Reject duplicate rule ids across the whole ruleset.

    Evidence is attributed by rule id, so a duplicate would make a detection
    impossible to trace back to the rule that produced it.
    """
    seen: set[str] = set()
    duplicates: set[str] = set()
    for rule in rules:
        if rule.id in seen:
            duplicates.add(rule.id)
        seen.add(rule.id)

    if duplicates:
        raise RulesetError("Duplicate detection rule id(s) found: " + ", ".join(sorted(duplicates)))
