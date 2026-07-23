"""Tests for confidence scoring, per docs/TESTING.md.

Each of the four properties docs/CONFIDENCE_SCORING.md ("Score Aggregation")
requires is asserted directly, since these are the guarantees the dashboard
and the FR-012 filtering system rely on.
"""

from __future__ import annotations

import pytest

from src.detection.models import EvidenceItem
from src.detection.scoring import (
    ConfidenceThresholds,
    calculate_confidence,
    score_label,
)


def evidence(*weights: int) -> list[EvidenceItem]:
    return [
        EvidenceItem(
            rule_id=f"RULE_{index}",
            type="network",
            pattern="pattern",
            matched_value="value",
            weight=weight,
        )
        for index, weight in enumerate(weights)
    ]


def test_no_evidence_scores_zero() -> None:
    """Zero means 'not detected' and must never be stored as a detection."""
    assert calculate_confidence([]) == 0


def test_single_strong_match_reaches_high() -> None:
    """Property 2: one high-weight signal is independently sufficient."""
    score = calculate_confidence(evidence(90))
    assert score == 90
    assert score_label(score) == "High"


def test_aggregation_has_diminishing_returns() -> None:
    """Property 1: combined weights must not simply sum."""
    score = calculate_confidence(evidence(50, 50))
    assert score < 100
    assert score == 75


def test_weak_signals_alone_cannot_reach_high() -> None:
    """Property 3: the corroboration cap holds however many weak signals pile up.

    Ten signals of weight 30 would combine to 97 under the raw formula.
    Without at least one medium-or-better signal the result must stay below
    the High threshold.
    """
    thresholds = ConfidenceThresholds(high=90, medium=60)
    score = calculate_confidence(evidence(*([30] * 10)), thresholds)

    assert score < thresholds.high
    assert score == thresholds.high - 1
    assert score_label(score, thresholds) == "Medium"


def test_one_corroborating_signal_lifts_the_cap() -> None:
    """The cap applies only while every signal is individually weak."""
    thresholds = ConfidenceThresholds(high=90, medium=60)
    weak_only = calculate_confidence(evidence(30, 30, 30, 30), thresholds)
    with_corroboration = calculate_confidence(evidence(30, 30, 30, 30, 60), thresholds)

    assert weak_only < thresholds.high
    assert with_corroboration >= thresholds.high


def test_scoring_is_deterministic_and_order_independent() -> None:
    """Property 4: identical evidence always yields an identical score."""
    first = calculate_confidence(evidence(85, 55, 30))
    repeated = calculate_confidence(evidence(85, 55, 30))
    reordered = calculate_confidence(evidence(30, 85, 55))

    assert first == repeated == reordered


def test_score_never_exceeds_one_hundred() -> None:
    assert calculate_confidence(evidence(*([95] * 8))) <= 100


def test_any_evidence_scores_at_least_one() -> None:
    """A matched signal must never round down to 0, which means 'not detected'."""
    assert calculate_confidence(evidence(1)) >= 1


@pytest.mark.parametrize(
    "score,expected",
    [(100, "High"), (90, "High"), (89, "Medium"), (60, "Medium"), (59, "Low"), (1, "Low")],
)
def test_default_labels_follow_detection_engine_bands(score: int, expected: str) -> None:
    """Defaults are 90/60 per docs/DETECTION_ENGINE.md Section 16."""
    assert score_label(score) == expected


def test_thresholds_are_configurable() -> None:
    """docs/CONFIDENCE_SCORING.md requires bands adjustable without code changes."""
    alternate = ConfidenceThresholds(high=75, medium=40)
    assert alternate.label_for(80) == "High"
    assert alternate.label_for(50) == "Medium"
    assert alternate.label_for(20) == "Low"


@pytest.mark.parametrize(
    "high,medium",
    [(60, 90), (50, 50), (101, 60), (90, 0)],
)
def test_invalid_thresholds_rejected(high: int, medium: int) -> None:
    with pytest.raises(ValueError):
        ConfidenceThresholds(high=high, medium=medium)
