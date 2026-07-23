"""Prospect scoring (completes FR-008).

Turns a website's detected advertising/marketing technologies into a single
0-100 prospect score and a Hot/Warm/Cold classification, so users can
prioritize which scanned domains are worth pursuing.

Renormalized weighting (see PHASE3_DECISIONS.md D-1)
----------------------------------------------------
FR-008 defines a four-component weighted score. The fourth component,
Website Quality (10%), depends on signals (SSL, mobile, site technology) the
Phase 2 Scanner Engine does not yet collect, so it is deferred. The three
implemented components are renormalized to a full 0-100 range:

    prospect_score = (0.40 * advertising_activity
                    + 0.30 * detection_confidence
                    + 0.20 * marketing_signals) / 0.90

Component definitions (each 0-100):
  - advertising_activity: breadth of *advertising* platforms (Google Ads,
    Meta Pixel, ...), with diminishing returns -- more platforms means a
    business investing more in paid acquisition.
  - detection_confidence: the strongest single detection's confidence, so a
    well-evidenced detection lifts the score more than a shaky one.
  - marketing_signals: breadth across *all* marketing technologies including
    analytics/tracking, rewarding a fuller marketing stack.

Classification bands are unchanged from FR-008:
    Hot 80-100, Warm 50-79, Cold 0-49.

The scorer is deterministic and pure: identical detections always yield the
same score, which keeps stored prospect scores comparable across scans.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional, Protocol, Sequence, runtime_checkable

# Component weights from FR-008. The absent Website Quality (0.10) is not
# listed; the three below sum to 0.90 and are renormalized by that sum.
ADVERTISING_WEIGHT = 0.40
CONFIDENCE_WEIGHT = 0.30
MARKETING_WEIGHT = 0.20
_WEIGHT_SUM = ADVERTISING_WEIGHT + CONFIDENCE_WEIGHT + MARKETING_WEIGHT  # 0.90

# Classification bands (FR-008).
HOT_THRESHOLD = 80
WARM_THRESHOLD = 50

CLASS_HOT = "Hot"
CLASS_WARM = "Warm"
CLASS_COLD = "Cold"

# Platforms that represent paid advertising activity. Everything else that is
# detected (e.g. Google Analytics) still counts toward marketing_signals, but
# not toward advertising_activity.
ADVERTISING_PLATFORMS: frozenset[str] = frozenset(
    {
        "Google Ads",
        "Meta Pixel",
        "TikTok Pixel",
        "Microsoft Advertising",
        "LinkedIn Insight Tag",
        "Pinterest Tag",
        "Snap Pixel",
    }
)


@runtime_checkable
class DetectionLike(Protocol):
    """Minimal shape the scorer needs from a detection.

    Satisfied by both the detection engine's ``PlatformDetection`` and the
    database ``Detection`` model, so prospect scoring works equally on a
    fresh scan's results and on stored rows (e.g. for backfill).
    """

    platform: str
    confidence: Optional[int]


@dataclass(frozen=True)
class ProspectScore:
    """A prospect score with its classification and component breakdown.

    The component fields make the score auditable -- the UI can show exactly
    why a domain scored the way it did, consistent with the platform's
    "explainable, evidence-driven" principle.
    """

    score: int
    classification: str
    advertising_activity: int
    detection_confidence: int
    marketing_signals: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _diminishing(count: int) -> float:
    """Map a platform count to 0-100 with diminishing returns.

    0 -> 0, 1 -> 50, 2 -> 75, 3 -> 87.5, ... asymptotic to 100. Each
    additional platform adds value but less than the previous one, so a
    single very common tag cannot dominate and stacking many tags cannot run
    away past 100.
    """
    if count <= 0:
        return 0.0
    return 100.0 * (1.0 - 0.5**count)


def classify(score: int) -> str:
    """Map a 0-100 prospect score to Hot / Warm / Cold (FR-008)."""
    if score >= HOT_THRESHOLD:
        return CLASS_HOT
    if score >= WARM_THRESHOLD:
        return CLASS_WARM
    return CLASS_COLD


def score_prospect(detections: Sequence[DetectionLike]) -> ProspectScore:
    """Compute the prospect score for one website from its detections.

    A website with no detections scores 0 (Cold): there is no advertising
    signal to qualify it as a prospect.
    """
    platforms = {d.platform for d in detections}
    if not platforms:
        return ProspectScore(
            score=0,
            classification=CLASS_COLD,
            advertising_activity=0,
            detection_confidence=0,
            marketing_signals=0,
        )

    ad_platforms = platforms & ADVERTISING_PLATFORMS

    advertising_activity = _diminishing(len(ad_platforms))
    marketing_signals = _diminishing(len(platforms))
    detection_confidence = float(max((d.confidence or 0) for d in detections))

    raw = (
        ADVERTISING_WEIGHT * advertising_activity
        + CONFIDENCE_WEIGHT * detection_confidence
        + MARKETING_WEIGHT * marketing_signals
    ) / _WEIGHT_SUM

    score = max(0, min(100, round(raw)))

    return ProspectScore(
        score=score,
        classification=classify(score),
        advertising_activity=round(advertising_activity),
        detection_confidence=round(detection_confidence),
        marketing_signals=round(marketing_signals),
    )
