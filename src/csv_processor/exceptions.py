"""Typed exceptions for the CSV Processing Engine.

Per docs/ERROR_HANDLING.md Section 6 ("CSV Processing Errors"): errors here
must stop processing and surface a clear, user-facing message -- never a
raw stack trace or internal path.
"""

from __future__ import annotations


class CSVProcessingError(Exception):
    """Base class for all CSV processing failures."""


class InvalidFileError(CSVProcessingError):
    """Wrong extension, unreadable, or corrupted file."""


class EmptyFileError(CSVProcessingError):
    """File contains no data rows."""


class FileTooLargeError(CSVProcessingError):
    """File exceeds the configured maximum size."""


class NoDomainColumnError(CSVProcessingError):
    """No column could be identified as containing website domains."""


class NoValidDomainsError(CSVProcessingError):
    """File was readable but contained zero valid domains after cleaning."""
