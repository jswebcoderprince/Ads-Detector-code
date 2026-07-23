from __future__ import annotations

import pytest

from src.csv_processor.normalizer import is_valid_domain, normalize_domain


@pytest.mark.parametrize(
    "raw_value,expected",
    [
        ("https://www.example.com", "example.com"),
        ("http://example.com", "example.com"),
        ("www.example.com", "example.com"),
        ("example.com", "example.com"),
        ("https://example.com/page", "example.com"),
        ("https://example.com/page?id=123", "example.com"),
        ("Example.COM", "example.com"),
        ("  example.com  ", "example.com"),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_normalize_domain(raw_value, expected) -> None:
    assert normalize_domain(raw_value) == expected


@pytest.mark.parametrize(
    "domain,expected",
    [
        ("example.com", True),
        ("business.co.uk", True),
        ("company.org", True),
        ("startup.io", True),
        ("hello", False),
        ("12345", False),
        ("abc@domain.com", False),
        ("example.", False),
        ("", False),
    ],
)
def test_is_valid_domain(domain, expected) -> None:
    assert is_valid_domain(domain) == expected
