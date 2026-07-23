"""Detects which CSV column contains website domain data.

Per docs/CSV_PROCESSING_ENGINE.md Section 7 ("CSV Column Detection"):
recognizes ``domain``, ``website``, ``url``, ``domain_name`` by name.
Falls back to scanning cell content for the column with the most
valid-looking domains, matching the priority order defined in
docs/FR-002_VALIDATE_CSV.md Section 1 ("exact match -> URL-related name ->
column with the highest number of valid domains") since
CSV_PROCESSING_ENGINE.md itself only documents the name-based path.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd

from src.csv_processor.normalizer import is_valid_domain, normalize_domain

_EXACT_NAMES = {"domain", "domain_name"}
_URL_LIKE_NAMES = {"website", "url", "website_url", "site", "web", "homepage"}


def detect_column_by_name(columns: list[str]) -> Optional[str]:
    """Priority 1 & 2: match column header names, case-insensitively."""
    normalized = {col.strip().lower(): col for col in columns}

    for candidate in normalized:
        if candidate in _EXACT_NAMES:
            return normalized[candidate]

    for candidate in normalized:
        if candidate in _URL_LIKE_NAMES:
            return normalized[candidate]

    return None


def detect_column_by_content(sample: pd.DataFrame, max_columns_to_check: int = 10) -> Optional[str]:
    """Priority 3: pick the column with the most valid-looking domains.

    Only used when column names give no match. Checks at most
    ``max_columns_to_check`` columns against a sample chunk to avoid
    scanning wide, irrelevant CSVs in full.
    """
    best_column: Optional[str] = None
    best_valid_count = 0

    for column in list(sample.columns)[:max_columns_to_check]:
        valid_count = 0
        for raw_value in sample[column].dropna():
            normalized = normalize_domain(str(raw_value))
            if normalized and is_valid_domain(normalized):
                valid_count += 1
        if valid_count > best_valid_count:
            best_valid_count = valid_count
            best_column = column

    return best_column if best_valid_count > 0 else None
