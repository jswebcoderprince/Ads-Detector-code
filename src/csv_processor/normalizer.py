"""Domain normalization and validity checking.

Per docs/CSV_PROCESSING_ENGINE.md Section 10 ("Domain Normalization"), the
engine removes ``http://``, ``https://``, ``www.``, and everything from the
first ``/`` onward, then lowercases the result. Query parameters and
fragments are removed as a direct consequence of stripping from the first
path separator, matching the worked example in Section 8
(``https://www.example.com/page`` -> ``example.com``).

Note: this module intentionally does *not* collapse arbitrary subdomains
down to a root domain (e.g. ``shop.example.com`` -> ``example.com``) --
that root-domain detection behavior belongs to FR-003, a related but
separate requirement document not in scope for this module. Only the
``www.`` prefix is stripped, per CSV_PROCESSING_ENGINE.md's explicit rule
list.
"""

from __future__ import annotations

import re
from typing import Optional

_PROTOCOL_PATTERN = re.compile(r"^https?://", re.IGNORECASE)
_WWW_PATTERN = re.compile(r"^www\.", re.IGNORECASE)

# Requires at least one label, a dot, and an alphabetic TLD of length >= 2.
# Rejects bare words ("hello"), numeric-only values ("12345"), and email
# addresses (which contain "@").
_VALID_DOMAIN_PATTERN = re.compile(
    r"^(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*\.[a-z]{2,}$"
)


def normalize_domain(raw_value: str) -> Optional[str]:
    """Convert a raw CSV cell value into a clean, lowercase domain.

    Returns None if the value is empty/whitespace-only after cleaning --
    callers treat None as "could not normalize" and route the record to
    invalid-record handling rather than raising here, since normalization
    failure is an expected, common case for messy uploaded data.
    """
    if raw_value is None:
        return None

    value = raw_value.strip()
    if not value:
        return None

    value = _PROTOCOL_PATTERN.sub("", value)
    value = _WWW_PATTERN.sub("", value)

    # Drop everything from the first path/query/fragment separator onward.
    for separator in ("/", "?", "#"):
        index = value.find(separator)
        if index != -1:
            value = value[:index]

    value = value.strip().lower()
    return value or None


def is_valid_domain(domain: str) -> bool:
    """Return True if ``domain`` looks like a real, scannable domain.

    Rejects: empty values, bare words without a TLD, numeric-only values,
    and email addresses.
    """
    if not domain:
        return False
    if "@" in domain:
        return False
    return bool(_VALID_DOMAIN_PATTERN.match(domain))
