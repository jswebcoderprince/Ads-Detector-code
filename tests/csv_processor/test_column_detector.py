from __future__ import annotations

import pandas as pd

from src.csv_processor.column_detector import (
    detect_column_by_content,
    detect_column_by_name,
)


def test_detects_exact_domain_column() -> None:
    assert detect_column_by_name(["id", "domain", "notes"]) == "domain"


def test_detects_url_like_column() -> None:
    assert detect_column_by_name(["company", "website"]) == "website"


def test_case_insensitive_matching() -> None:
    assert detect_column_by_name(["Company", "Website_URL"]) == "Website_URL"


def test_returns_none_when_no_match() -> None:
    assert detect_column_by_name(["id", "company_name", "notes"]) is None


def test_detects_column_by_content_when_names_dont_match() -> None:
    sample = pd.DataFrame(
        {
            "col_a": ["not a domain", "random text", "hello"],
            "col_b": ["example.com", "test.com", "business.co.uk"],
        }
    )
    assert detect_column_by_content(sample) == "col_b"


def test_content_detection_returns_none_when_nothing_valid() -> None:
    sample = pd.DataFrame({"col_a": ["hello", "12345", "random"]})
    assert detect_column_by_content(sample) is None
