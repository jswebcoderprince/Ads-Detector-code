"""Tests for detection ruleset loading and validation.

docs/TESTING.md requires that invalid configuration fail loudly. A silently
skipped rule becomes a false negative during scanning, which is far harder
to notice than a startup error -- so every malformed-input case here asserts
that loading raises rather than degrades.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.detection.exceptions import InvalidRuleError, RulesetError
from src.detection.ruleset import load_ruleset

SHIPPED_RULES = Path("src/detection/rules")


def write_rules(directory: Path, name: str, content: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(content, encoding="utf-8")
    return path


VALID_RULE = """
- id: TEST_001
  platform: Test Platform
  type: network
  pattern: example.com/track
  weight: 90
  description: Test rule.
"""


def test_loads_valid_ruleset(tmp_path: Path) -> None:
    write_rules(tmp_path, "test.yaml", VALID_RULE)
    rules = load_ruleset(tmp_path)

    assert len(rules) == 1
    assert rules[0].id == "TEST_001"
    assert rules[0].weight == 90
    assert rules[0].match == "substring"
    assert rules[0].compiled is None


def test_regex_rules_are_compiled_at_load_time(tmp_path: Path) -> None:
    write_rules(
        tmp_path,
        "regex.yaml",
        """
- id: TEST_REGEX
  platform: Test Platform
  type: javascript
  match: regex
  pattern: "fbq\\\\s*\\\\("
  weight: 85
""",
    )
    rules = load_ruleset(tmp_path)
    assert rules[0].compiled is not None
    assert rules[0].compiled.search("fbq (") is not None


def test_missing_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(RulesetError, match="not found"):
        load_ruleset(tmp_path / "does_not_exist")


def test_empty_directory_raises(tmp_path: Path) -> None:
    tmp_path.mkdir(exist_ok=True)
    with pytest.raises(RulesetError, match="No detection rule files"):
        load_ruleset(tmp_path)


def test_malformed_yaml_raises(tmp_path: Path) -> None:
    write_rules(tmp_path, "bad.yaml", "- id: TEST\n  platform: [unclosed\n")
    with pytest.raises(RulesetError):
        load_ruleset(tmp_path)


def test_non_list_document_raises(tmp_path: Path) -> None:
    write_rules(tmp_path, "bad.yaml", "id: TEST_001\nplatform: Test\n")
    with pytest.raises(RulesetError, match="must contain a list"):
        load_ruleset(tmp_path)


@pytest.mark.parametrize("field", ["id", "platform", "type", "pattern", "weight"])
def test_missing_required_field_raises(tmp_path: Path, field: str) -> None:
    rule = {
        "id": "TEST_001",
        "platform": "Test Platform",
        "type": "network",
        "pattern": "example.com",
        "weight": 90,
    }
    del rule[field]
    body = "\n".join(f"  {key}: {value}" for key, value in rule.items())
    write_rules(tmp_path, "bad.yaml", f"-\n{body}\n")

    with pytest.raises(InvalidRuleError, match="missing required field"):
        load_ruleset(tmp_path)


def test_unknown_pattern_type_raises(tmp_path: Path) -> None:
    write_rules(
        tmp_path,
        "bad.yaml",
        "- id: TEST_001\n  platform: Test\n  type: telepathy\n" "  pattern: x\n  weight: 50\n",
    )
    with pytest.raises(InvalidRuleError, match="unknown type"):
        load_ruleset(tmp_path)


@pytest.mark.parametrize("weight", [0, -5, 101, "heavy"])
def test_invalid_weight_raises(tmp_path: Path, weight: object) -> None:
    write_rules(
        tmp_path,
        "bad.yaml",
        f"- id: TEST_001\n  platform: Test\n  type: network\n"
        f"  pattern: x\n  weight: {weight}\n",
    )
    with pytest.raises(InvalidRuleError):
        load_ruleset(tmp_path)


def test_invalid_regex_raises_naming_the_rule(tmp_path: Path) -> None:
    write_rules(
        tmp_path,
        "bad.yaml",
        "- id: TEST_BAD_REGEX\n  platform: Test\n  type: javascript\n"
        '  match: regex\n  pattern: "([unclosed"\n  weight: 50\n',
    )
    with pytest.raises(InvalidRuleError, match="TEST_BAD_REGEX"):
        load_ruleset(tmp_path)


def test_duplicate_rule_ids_rejected(tmp_path: Path) -> None:
    write_rules(tmp_path, "a.yaml", VALID_RULE)
    write_rules(tmp_path, "b.yaml", VALID_RULE)

    with pytest.raises(RulesetError, match="Duplicate detection rule id"):
        load_ruleset(tmp_path)


# --- The ruleset actually shipped with the application ----------------------


def test_shipped_ruleset_loads() -> None:
    """The bundled rules must always be valid; this guards edits to them."""
    rules = load_ruleset(SHIPPED_RULES)
    assert len(rules) > 0


def test_shipped_ruleset_covers_documented_platforms() -> None:
    """All eight platforms from docs/DETECTION_ENGINE.md Section 7."""
    platforms = {rule.platform for rule in load_ruleset(SHIPPED_RULES)}

    assert platforms == {
        "Google Ads",
        "Google Analytics",
        "Meta Pixel",
        "TikTok Pixel",
        "Microsoft Advertising",
        "LinkedIn Insight Tag",
        "Pinterest Tag",
        "Snap Pixel",
    }


def test_every_shipped_platform_has_a_strong_signal() -> None:
    """Each platform needs at least one rule able to reach High on its own.

    Without this, a platform could only ever be detected at Medium, making
    it invisible to a user filtering for high-confidence results (FR-012).
    """
    best: dict[str, int] = {}
    for rule in load_ruleset(SHIPPED_RULES):
        best[rule.platform] = max(best.get(rule.platform, 0), rule.weight)

    weak = {platform: weight for platform, weight in best.items() if weight < 90}
    assert not weak, f"platforms with no High-capable rule: {weak}"
