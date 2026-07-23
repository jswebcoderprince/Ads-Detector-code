"""Typed data structures for detection rules, evidence, and results.

Per docs/CODING_STANDARDS.md ("Type Safety"), data crossing module
boundaries is expressed as explicit dataclasses rather than dictionaries.

The shapes here mirror docs/DETECTION_ENGINE.md Section 14 ("Rule
Structure") and Section 15 ("Evidence System"): every rule carries an id,
platform, pattern type, pattern value, confidence weight, and description;
every detection carries the evidence that produced it.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional, Pattern

# Signal sources the Scanner Engine collects, per DETECTION_ENGINE.md
# Section 5 ("Detection Input Data"). A rule's `type` selects which of these
# it is matched against.
PATTERN_TYPES: frozenset[str] = frozenset({"javascript", "network", "cookie", "html", "header"})

MATCH_MODES: frozenset[str] = frozenset({"substring", "regex"})


@dataclass(frozen=True)
class DetectionRule:
    """A single pattern-matching rule, loaded from the YAML ruleset."""

    id: str
    platform: str
    type: str
    pattern: str
    weight: int
    description: str = ""
    match: str = "substring"

    # Compiled once at load time rather than per scanned page. A ruleset is
    # matched against every domain in a scan, so compiling per match would
    # repeat the same work thousands of times.
    compiled: Optional[Pattern[str]] = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class EvidenceItem:
    """One concrete signal supporting a detection.

    docs/AI_IMPLEMENTATION_RULES.md Section 7 forbids bare assertions like
    "Google Ads Found" -- a detection must always be able to show what was
    actually observed. ``matched_value`` is that observation.
    """

    rule_id: str
    type: str
    pattern: str
    matched_value: str
    weight: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlatformDetection:
    """One platform detected on one website, with its supporting evidence."""

    platform: str
    confidence: int
    confidence_label: str
    evidence: list[EvidenceItem]

    def evidence_json(self) -> str:
        """Serialize evidence for the ``detections.evidence`` TEXT column.

        Stored as JSON so the dashboard can render the per-signal breakdown
        that docs/CONFIDENCE_SCORING.md ("Future Improvements") describes,
        without a schema change later.
        """
        return json.dumps([item.to_dict() for item in self.evidence])

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "confidence": self.confidence,
            "confidence_label": self.confidence_label,
            "evidence": [item.to_dict() for item in self.evidence],
        }


def compile_rule_pattern(rule_id: str, pattern: str, match_mode: str) -> Optional[Pattern[str]]:
    """Compile a rule's pattern when it is a regex; return None for substrings.

    Regex compilation happens at ruleset load time so that a malformed
    pattern fails immediately with the offending rule id, rather than during
    a scan of a live website.
    """
    if match_mode != "regex":
        return None

    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        # Imported here to avoid a circular import at module load.
        from src.detection.exceptions import InvalidRuleError

        raise InvalidRuleError(
            f"Rule '{rule_id}' has an invalid regular expression: {exc}"
        ) from exc
