"""Tests for the Detection Engine.

docs/AI_IMPLEMENTATION_RULES.md Section 12 requires every new detection rule
to be tested for correct detection, false positives, and false negatives --
all three are covered here against the shipped ruleset.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.detection.engine import MAX_EVIDENCE_LENGTH, DetectionEngine
from src.detection.models import DetectionRule
from src.detection.ruleset import load_ruleset
from src.scanner.models import ScanArtifacts

SHIPPED_RULES = Path("src/detection/rules")


@pytest.fixture()
def engine() -> DetectionEngine:
    return DetectionEngine(load_ruleset(SHIPPED_RULES))


def rule(**overrides: object) -> DetectionRule:
    defaults: dict[str, object] = {
        "id": "TEST_001",
        "platform": "Test Platform",
        "type": "network",
        "pattern": "tracker.example",
        "weight": 90,
    }
    defaults.update(overrides)
    return DetectionRule(**defaults)  # type: ignore[arg-type]


# --- Correct detection ------------------------------------------------------


def test_detects_meta_pixel_from_request_and_cookie(engine: DetectionEngine) -> None:
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=["https://www.facebook.com/tr?id=123&ev=PageView"],
        inline_scripts=["fbq('init', '123');"],
        cookie_names=["_fbp"],
    )

    detections = engine.analyze(artifacts.signal_map(), domain="shop.example")
    platforms = {item.platform for item in detections}

    assert "Meta Pixel" in platforms
    meta = next(item for item in detections if item.platform == "Meta Pixel")
    assert meta.confidence_label == "High"


def test_detects_multiple_platforms_independently(engine: DetectionEngine) -> None:
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=[
            "https://www.googleadservices.com/pagead/conversion.js",
            "https://analytics.tiktok.com/i18n/pixel/events.js",
            "https://bat.bing.com/bat.js",
        ],
    )

    platforms = {item.platform for item in engine.analyze(artifacts.signal_map())}

    assert {"Google Ads", "TikTok Pixel", "Microsoft Advertising"} <= platforms


def test_every_detection_carries_evidence(engine: DetectionEngine) -> None:
    """docs/AI_IMPLEMENTATION_RULES.md Section 7 forbids bare assertions."""
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=["https://www.googleadservices.com/pagead/conversion.js"],
    )

    detections = engine.analyze(artifacts.signal_map())
    assert detections

    for detection in detections:
        assert detection.evidence
        for item in detection.evidence:
            assert item.rule_id
            assert item.matched_value
            assert item.weight >= 1


def test_results_sorted_by_confidence_descending(engine: DetectionEngine) -> None:
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=["https://www.facebook.com/tr?id=1"],
        cookie_names=["_ga"],
    )

    detections = engine.analyze(artifacts.signal_map())
    confidences = [item.confidence for item in detections]
    assert confidences == sorted(confidences, reverse=True)


# --- False positives --------------------------------------------------------


def test_clean_site_yields_no_detections(engine: DetectionEngine) -> None:
    artifacts = ScanArtifacts(
        domain="plain.example",
        html="<html><body><h1>Hello</h1></body></html>",
        script_urls=["https://plain.example/static/app.js"],
        request_urls=["https://plain.example/style.css"],
    )

    assert engine.analyze(artifacts.signal_map()) == []


def test_empty_artifacts_yield_no_detections(engine: DetectionEngine) -> None:
    assert engine.analyze(ScanArtifacts(domain="x.example").signal_map()) == []


def test_platform_with_no_evidence_is_omitted_not_zero_scored(
    engine: DetectionEngine,
) -> None:
    """docs/CONFIDENCE_SCORING.md forbids storing zero-confidence entries."""
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=["https://www.facebook.com/tr?id=1"],
    )

    detections = engine.analyze(artifacts.signal_map())
    assert all(item.confidence > 0 for item in detections)
    assert "Snap Pixel" not in {item.platform for item in detections}


def test_minified_bundle_does_not_trigger_measurement_id_rules(
    engine: DetectionEngine,
) -> None:
    """Regression: an unanchored G-/AW- pattern matched ordinary minified JS.

    Observed against a live site that runs no GA4 tag but still matched
    ``G-[A-Z0-9]{8,}`` inside its bundle. Measurement and conversion IDs are
    always quoted string literals, so the rules are anchored to quotes.
    """
    artifacts = ScanArtifacts(
        domain="bundle.example",
        inline_scripts=[
            "P.declare('homepage-string-translation-store',{X:1});"
            "var t=G-ABCDEFGH12;function AW-9988776(){}"
        ],
    )

    platforms = {item.platform for item in engine.analyze(artifacts.signal_map())}
    assert "Google Analytics" not in platforms
    assert "Google Ads" not in platforms


def test_quoted_measurement_ids_still_detected(engine: DetectionEngine) -> None:
    """The anti-false-positive anchoring must not cause false negatives."""
    artifacts = ScanArtifacts(
        domain="real.example",
        inline_scripts=["gtag('config', 'G-ABC1234567');", 'gtag("config","AW-123456789");'],
    )

    platforms = {item.platform for item in engine.analyze(artifacts.signal_map())}
    assert "Google Analytics" in platforms
    assert "Google Ads" in platforms


def test_shared_gtag_loader_alone_does_not_reach_high(engine: DetectionEngine) -> None:
    """Google Ads and Analytics share gtag.js, so it is deliberately weak.

    A site running only Google Analytics must not be reported as a
    high-confidence Google Ads prospect -- that is the exact false positive
    docs/DETECTION_ENGINE.md Section 17 warns about.
    """
    artifacts = ScanArtifacts(
        domain="shop.example",
        script_urls=["https://www.googletagmanager.com/gtag/js?id=G-ABCD1234"],
    )

    detections = {item.platform: item for item in engine.analyze(artifacts.signal_map())}

    if "Google Ads" in detections:
        assert detections["Google Ads"].confidence_label != "High"


# --- False negatives --------------------------------------------------------


def test_detects_pixel_injected_at_runtime_via_requests(engine: DetectionEngine) -> None:
    """A tag manager-injected pixel appears only in network traffic.

    docs/KNOWN_LIMITATIONS.md Section 6 flags client-side rendering as a
    detection risk; capturing requests is what mitigates it.
    """
    artifacts = ScanArtifacts(
        domain="spa.example",
        html="<html><body><div id='root'></div></body></html>",
        request_urls=["https://www.facebook.com/tr?id=99&ev=PageView"],
    )

    platforms = {item.platform for item in engine.analyze(artifacts.signal_map())}
    assert "Meta Pixel" in platforms


def test_minified_and_spaced_calls_both_match(engine: DetectionEngine) -> None:
    """Regex rules allow whitespace so formatting does not defeat detection."""
    minified = ScanArtifacts(domain="a.example", inline_scripts=["fbq('track','x')"])
    spaced = ScanArtifacts(domain="b.example", inline_scripts=["fbq ('track', 'x')"])

    assert any(item.platform == "Meta Pixel" for item in engine.analyze(minified.signal_map()))
    assert any(item.platform == "Meta Pixel" for item in engine.analyze(spaced.signal_map()))


def test_matching_is_case_insensitive(engine: DetectionEngine) -> None:
    artifacts = ScanArtifacts(
        domain="shop.example",
        request_urls=["https://WWW.GOOGLEADSERVICES.COM/pagead/conversion.js"],
    )
    platforms = {item.platform for item in engine.analyze(artifacts.signal_map())}
    assert "Google Ads" in platforms


# --- Scoring integration ----------------------------------------------------


def test_repeated_matches_of_one_rule_count_once() -> None:
    """Twenty beacons from one rule are one piece of evidence, not twenty."""
    engine = DetectionEngine([rule(weight=50)])

    once = engine.analyze({"network": ["https://tracker.example/a"]})
    many = engine.analyze({"network": [f"https://tracker.example/{index}" for index in range(20)]})

    assert once[0].confidence == many[0].confidence
    assert len(many[0].evidence) == 1


def test_distinct_rules_do_accumulate() -> None:
    engine = DetectionEngine(
        [
            rule(id="A", weight=50, pattern="tracker.example"),
            rule(id="B", weight=50, pattern="beacon.example"),
        ]
    )

    single = engine.analyze({"network": ["https://tracker.example/x"]})
    both = engine.analyze({"network": ["https://tracker.example/x", "https://beacon.example/y"]})

    assert both[0].confidence > single[0].confidence


def test_long_matched_values_are_truncated_in_evidence() -> None:
    """Whole inline bundles must not be copied into the detections table."""
    engine = DetectionEngine([rule(type="javascript", pattern="fbq")])
    huge = "x" * 50_000 + "fbq(" + "y" * 50_000

    detections = engine.analyze({"javascript": [huge]})

    assert detections
    assert len(detections[0].evidence[0].matched_value) <= MAX_EVIDENCE_LENGTH + 6


def test_evidence_serializes_to_json() -> None:
    engine = DetectionEngine([rule()])
    detections = engine.analyze({"network": ["https://tracker.example/x"]})

    payload = detections[0].evidence_json()
    assert "TEST_001" in payload
    assert payload.startswith("[")


def test_engine_reports_its_platform_coverage(engine: DetectionEngine) -> None:
    assert len(engine.platforms) == 8
    assert engine.rule_count > 8
