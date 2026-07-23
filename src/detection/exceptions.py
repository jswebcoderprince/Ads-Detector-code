"""Typed exceptions for the Detection Engine and Confidence Scoring.

Per docs/ERROR_HANDLING.md, failures are raised as typed exceptions carrying
a clear message rather than surfacing raw parse or regex errors.
"""

from __future__ import annotations


class DetectionError(Exception):
    """Base class for all detection failures."""


class RulesetError(DetectionError):
    """Ruleset files are missing, unreadable, or structurally invalid.

    docs/CONFIDENCE_SCORING.md ("Error Handling") requires that a missing or
    malformed scoring configuration fails the scan with a clear error rather
    than silently falling back to defaults, since wrong weights would produce
    misleading scores. The same reasoning applies to the rules themselves.
    """


class InvalidRuleError(RulesetError):
    """A single rule is missing required fields or has an invalid value."""
