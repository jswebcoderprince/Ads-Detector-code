"""Confidence scoring for detections (FR-008).

Implements docs/CONFIDENCE_SCORING.md.

Threshold conflict, resolved
----------------------------
Three documents specified different confidence bands:

    FR-008_CONFIDENCE_SCORING.md:            High 80-100, Medium 50-79, Low 20-49
    docs/DETECTION_ENGINE.md   Section 16:   High 90-100, Medium 60-89, Low <60
    docs/CONFIDENCE_SCORING.md "Score Scale": High 75-100, Medium 40-74, Low 1-39

FR-008 is used here, per an explicit project decision, because it is the only
one of the three backed by acceptance criteria (AC-002). The two design docs
have been reconciled to match it. The bands remain configurable
(CONFIDENCE_SCORING.md "Functional Requirements": thresholds "must be
configurable ... without requiring code changes"), so this is a default, not
a hardcoded assumption.

FR-008 leaves 1-19 undefined (it lists Low as 20-49 and None as 0). Because
"any matched evidence scores at least 1" and 0 alone means "not detected",
scores of 1-19 are labelled Low: there is no "detected but None" state.

Aggregation model
-----------------
docs/CONFIDENCE_SCORING.md ("Score Aggregation") requires four properties:

  1. Diminishing returns, not summation -- redundant weak signals must not
     inflate a score.
  2. A single strong match can independently reach High.
  3. Multiple low-weight matches alone cannot reach High without at least
     one medium- or high-weight corroborating signal.
  4. Determinism -- identical evidence always yields an identical score.

These are satisfied by combining weights as independent probabilities:

    score = 1 - product(1 - w_i / 100)

which is monotonic, order-independent, and naturally diminishing (each
additional signal closes a fraction of the remaining gap to 100 rather than
adding a fixed amount). Property 2 holds because a single weight of 90 maps
to exactly 90. Property 3 is *not* automatic under this formula -- ten
weak signals of 30 would otherwise combine to 97 -- so it is enforced
explicitly by ``_corroboration_cap``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from src.detection.models import EvidenceItem

# Defaults from FR-008_CONFIDENCE_SCORING.md (High 80-100, Medium 50-79).
DEFAULT_HIGH_THRESHOLD = 80
DEFAULT_MEDIUM_THRESHOLD = 50

LABEL_HIGH = "High"
LABEL_MEDIUM = "Medium"
LABEL_LOW = "Low"


@dataclass(frozen=True)
class ConfidenceThresholds:
    """Configurable score boundaries for categorical confidence labels."""

    high: int = DEFAULT_HIGH_THRESHOLD
    medium: int = DEFAULT_MEDIUM_THRESHOLD

    def __post_init__(self) -> None:
        if not 1 <= self.medium < self.high <= 100:
            raise ValueError(
                "Confidence thresholds must satisfy 1 <= medium < high <= 100; "
                f"got medium={self.medium}, high={self.high}."
            )

    def label_for(self, score: int) -> str:
        if score >= self.high:
            return LABEL_HIGH
        if score >= self.medium:
            return LABEL_MEDIUM
        return LABEL_LOW


def _corroboration_cap(weights: Sequence[int], thresholds: ConfidenceThresholds) -> int:
    """Ceiling imposed when no single signal is itself medium-or-better.

    docs/CONFIDENCE_SCORING.md: "Multiple low-weight matches alone cannot
    push a score into the High Confidence range without at least one medium-
    or high-weight corroborating signal."

    Without this cap the aggregation formula would let a pile of weak,
    individually-unconvincing signals reach High -- exactly the false
    positive mode that docs/DETECTION_ENGINE.md Section 17 warns against.
    """
    if any(weight >= thresholds.medium for weight in weights):
        return 100
    return thresholds.high - 1


def calculate_confidence(
    evidence: Sequence[EvidenceItem],
    thresholds: ConfidenceThresholds | None = None,
) -> int:
    """Combine evidence weights into a single 1-100 confidence score.

    Returns 0 only when there is no evidence at all. Callers must treat 0 as
    "no detection" and omit the technology from results entirely, per
    docs/CONFIDENCE_SCORING.md ("Error Handling"): a zero-confidence entry
    must never be stored.
    """
    if not evidence:
        return 0

    thresholds = thresholds or ConfidenceThresholds()
    weights = [item.weight for item in evidence]

    remaining = 1.0
    for weight in weights:
        remaining *= 1.0 - (weight / 100.0)

    raw_score = (1.0 - remaining) * 100.0
    score = int(round(raw_score))

    score = min(score, _corroboration_cap(weights, thresholds))

    # Any matched evidence means the technology was observed, so the floor is
    # 1 rather than 0 -- 0 is reserved for "not detected".
    return max(1, min(100, score))


def score_label(score: int, thresholds: ConfidenceThresholds | None = None) -> str:
    """Map a numeric score to its categorical label."""
    return (thresholds or ConfidenceThresholds()).label_for(score)
