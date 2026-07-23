"""Tests for prospect scoring (FR-008, renormalized per PHASE3_DECISIONS.md D-1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pytest

from src.scoring.prospect import (
    CLASS_COLD,
    CLASS_HOT,
    CLASS_WARM,
    ProspectScore,
    classify,
    score_prospect,
)


@dataclass
class Det:
    """Minimal DetectionLike stand-in."""

    platform: str
    confidence: Optional[int]


def dets(*pairs: tuple[str, int]) -> list[Det]:
    return [Det(platform=p, confidence=c) for p, c in pairs]


# --- Empty / no detections --------------------------------------------------


def test_no_detections_scores_zero_cold() -> None:
    result = score_prospect([])
    assert result.score == 0
    assert result.classification == CLASS_COLD
    assert result.advertising_activity == 0
    assert result.detection_confidence == 0
    assert result.marketing_signals == 0


# --- Determinism ------------------------------------------------------------


def test_scoring_is_deterministic_and_order_independent() -> None:
    a = score_prospect(dets(("Google Ads", 90), ("Meta Pixel", 80)))
    b = score_prospect(dets(("Meta Pixel", 80), ("Google Ads", 90)))
    assert a == b


# --- Component behavior -----------------------------------------------------


def test_more_ad_platforms_increase_score() -> None:
    one = score_prospect(dets(("Google Ads", 90)))
    two = score_prospect(dets(("Google Ads", 90), ("Meta Pixel", 90)))
    three = score_prospect(dets(("Google Ads", 90), ("Meta Pixel", 90), ("TikTok Pixel", 90)))
    assert one.score < two.score < three.score


def test_higher_confidence_increases_score() -> None:
    low = score_prospect(dets(("Google Ads", 40)))
    high = score_prospect(dets(("Google Ads", 95)))
    assert high.score > low.score


def test_confidence_component_uses_strongest_detection() -> None:
    result = score_prospect(dets(("Google Ads", 30), ("Meta Pixel", 95)))
    assert result.detection_confidence == 95


def test_analytics_counts_as_marketing_not_advertising() -> None:
    """Google Analytics lifts marketing_signals but not advertising_activity."""
    ads_only = score_prospect(dets(("Google Ads", 80)))
    ads_plus_analytics = score_prospect(dets(("Google Ads", 80), ("Google Analytics", 80)))

    # advertising_activity is unchanged (still one ad platform)...
    assert ads_plus_analytics.advertising_activity == ads_only.advertising_activity
    # ...but marketing_signals rises (two total technologies)...
    assert ads_plus_analytics.marketing_signals > ads_only.marketing_signals
    # ...so the overall score rises.
    assert ads_plus_analytics.score > ads_only.score


def test_analytics_only_site_is_not_a_hot_prospect() -> None:
    result = score_prospect(dets(("Google Analytics", 90)))
    assert result.advertising_activity == 0
    assert result.classification in (CLASS_COLD, CLASS_WARM)
    assert result.classification != CLASS_HOT


def test_diminishing_returns_on_advertising() -> None:
    """The 2nd platform adds less than the 1st (diminishing returns)."""
    one = score_prospect(dets(("Google Ads", 100)))
    two = score_prospect(dets(("Google Ads", 100), ("Meta Pixel", 100)))
    three = score_prospect(dets(("Google Ads", 100), ("Meta Pixel", 100), ("TikTok Pixel", 100)))
    assert (two.score - one.score) > (three.score - two.score)


# --- Bounds -----------------------------------------------------------------


def test_score_never_exceeds_100() -> None:
    result = score_prospect(
        dets(
            *[
                (p, 100)
                for p in [
                    "Google Ads",
                    "Meta Pixel",
                    "TikTok Pixel",
                    "Microsoft Advertising",
                    "LinkedIn Insight Tag",
                    "Pinterest Tag",
                    "Snap Pixel",
                    "Google Analytics",
                ]
            ]
        )
    )
    assert result.score <= 100


def test_full_stack_high_confidence_is_hot() -> None:
    result = score_prospect(
        dets(
            ("Google Ads", 100), ("Meta Pixel", 100), ("TikTok Pixel", 95), ("Google Analytics", 90)
        )
    )
    assert result.classification == CLASS_HOT


def test_missing_confidence_treated_as_zero() -> None:
    result = score_prospect([Det(platform="Google Ads", confidence=None)])
    assert result.detection_confidence == 0
    assert isinstance(result, ProspectScore)


# --- Classification bands (FR-008: Hot 80-100, Warm 50-79, Cold 0-49) -------


@pytest.mark.parametrize(
    "score,expected",
    [
        (100, CLASS_HOT),
        (80, CLASS_HOT),
        (79, CLASS_WARM),
        (50, CLASS_WARM),
        (49, CLASS_COLD),
        (0, CLASS_COLD),
    ],
)
def test_classify_bands(score: int, expected: str) -> None:
    assert classify(score) == expected


def test_classification_matches_score() -> None:
    for d in [
        dets(("Google Ads", 95), ("Meta Pixel", 95), ("TikTok Pixel", 95)),
        dets(("Google Ads", 70)),
        dets(("Google Analytics", 30)),
    ]:
        result = score_prospect(d)
        assert result.classification == classify(result.score)
