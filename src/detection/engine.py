"""Rule-based Detection Engine (FR-007).

Implements docs/DETECTION_ENGINE.md: raw scanner output in, evidence-backed
platform detections out.

The engine is deliberately not machine-learning based. docs/TECH_STACK.md
("Detection Rules") and docs/AI_IMPLEMENTATION_RULES.md Section 7 both
require detection to stay rule-based, evidence-driven, and explainable --
every detection this module emits can name the exact rule and the exact
matched text that produced it.

Input is a plain ``dict[str, list[str]]`` of signals (see
``ScanArtifacts.signal_map``) rather than the scanner's own type, so the
Detection Engine has no dependency on the Scanner Engine and can be tested
against fixtures alone.
"""

from __future__ import annotations

import logging
from typing import Iterable, Mapping, Optional, Sequence

from src.detection.models import DetectionRule, EvidenceItem, PlatformDetection
from src.detection.scoring import ConfidenceThresholds, calculate_confidence
from src.utils.logger import get_logger, log_with_context

logger = get_logger("detection")

# Longest excerpt of a matched signal stored as evidence. Inline scripts and
# full HTML documents can be megabytes; storing them whole would bloat the
# detections table without making the evidence any more convincing.
MAX_EVIDENCE_LENGTH = 200


def _excerpt(value: str, pattern: str, match_start: int) -> str:
    """Return a short, centered excerpt of the text around the match."""
    if len(value) <= MAX_EVIDENCE_LENGTH:
        return value

    window = MAX_EVIDENCE_LENGTH // 2
    start = max(0, match_start - window // 2)
    end = min(len(value), start + MAX_EVIDENCE_LENGTH)
    excerpt = value[start:end]

    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(value) else ""
    return f"{prefix}{excerpt}{suffix}"


def _find_match(rule: DetectionRule, value: str) -> Optional[str]:
    """Return an evidence excerpt if ``rule`` matches ``value``, else None."""
    if rule.compiled is not None:
        found = rule.compiled.search(value)
        if found is None:
            return None
        return _excerpt(value, rule.pattern, found.start())

    position = value.lower().find(rule.pattern.lower())
    if position == -1:
        return None
    return _excerpt(value, rule.pattern, position)


class DetectionEngine:
    """Matches a loaded ruleset against collected website signals."""

    def __init__(
        self,
        rules: Sequence[DetectionRule],
        thresholds: ConfidenceThresholds | None = None,
    ) -> None:
        self._rules = list(rules)
        self._thresholds = thresholds or ConfidenceThresholds()

    @property
    def rule_count(self) -> int:
        return len(self._rules)

    @property
    def platforms(self) -> set[str]:
        """Every platform the current ruleset is capable of detecting."""
        return {rule.platform for rule in self._rules}

    def label_for(self, score: int) -> str:
        """Map a confidence score to its High/Medium/Low label.

        Uses this engine's configured thresholds, so a scan_result's stored
        ``confidence_level`` matches the labels shown on its detections.
        """
        return self._thresholds.label_for(score)

    def analyze(
        self, signals: Mapping[str, Iterable[str]], domain: str = ""
    ) -> list[PlatformDetection]:
        """Run every rule against ``signals`` and return scored detections.

        Args:
            signals: Mapping of pattern type ("javascript", "network",
                "cookie", "html", "header") to the observed values of that
                type. Typically ``ScanArtifacts.signal_map()``.
            domain: Domain being analyzed, used only for log context.

        Returns:
            One ``PlatformDetection`` per platform with at least one matching
            rule, sorted by confidence descending then platform name.
            Platforms with no evidence are omitted entirely rather than
            returned with a zero score, per docs/CONFIDENCE_SCORING.md
            ("Error Handling").
        """
        # Materialize once: several rules share a pattern type, and the
        # caller may pass generators.
        by_type: dict[str, list[str]] = {key: list(values) for key, values in signals.items()}

        evidence_by_platform: dict[str, list[EvidenceItem]] = {}

        for rule in self._rules:
            candidates = by_type.get(rule.type)
            if not candidates:
                continue

            for value in candidates:
                if not value:
                    continue

                matched = _find_match(rule, value)
                if matched is None:
                    continue

                evidence_by_platform.setdefault(rule.platform, []).append(
                    EvidenceItem(
                        rule_id=rule.id,
                        type=rule.type,
                        pattern=rule.pattern,
                        matched_value=matched,
                        weight=rule.weight,
                    )
                )
                # One match per rule is enough. A rule that fires against
                # twenty separate requests is not twenty independent pieces
                # of evidence, and counting it as such would inflate the
                # score exactly as docs/CONFIDENCE_SCORING.md forbids.
                break

        detections: list[PlatformDetection] = []
        for platform, evidence in evidence_by_platform.items():
            confidence = calculate_confidence(evidence, self._thresholds)
            if confidence <= 0:
                continue

            detections.append(
                PlatformDetection(
                    platform=platform,
                    confidence=confidence,
                    confidence_label=self._thresholds.label_for(confidence),
                    evidence=evidence,
                )
            )

        detections.sort(key=lambda item: (-item.confidence, item.platform))

        if detections:
            log_with_context(
                logger,
                logging.INFO,
                "detections found",
                domain=domain,
                platform_count=len(detections),
                platforms=[item.platform for item in detections],
            )
        else:
            log_with_context(logger, logging.DEBUG, "no detections", domain=domain)

        return detections
