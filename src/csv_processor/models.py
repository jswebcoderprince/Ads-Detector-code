"""Result data structures for the CSV Processing Engine.

Per docs/CSV_PROCESSING_ENGINE.md Section 12 ("Processing Result"), a
processing run produces four distinct outputs: Clean Domain List, Invalid
Records, Duplicate Records, and a Processing Report. ``ProcessingResult``
keeps these as separate fields on purpose -- they must never be merged
back into a single collection, since only ``clean_domains`` is allowed to
reach the database/scan queue (Section 14).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class InvalidRecord:
    """A row that could not be treated as a valid, scannable domain."""

    original_value: str
    reason: str


@dataclass
class ProcessingResult:
    """The complete, strictly-separated output of one CSV processing run."""

    source_file_name: str
    detected_column: str
    total_rows: int
    clean_domains: list[str] = field(default_factory=list)
    invalid_records: list[InvalidRecord] = field(default_factory=list)
    duplicate_count: int = 0

    @property
    def valid_count(self) -> int:
        return len(self.clean_domains)

    @property
    def invalid_count(self) -> int:
        return len(self.invalid_records)

    def report(self) -> dict[str, object]:
        """Summary matching the preview format in CSV_PROCESSING_ENGINE.md s11."""
        return {
            "source_file_name": self.source_file_name,
            "detected_column": self.detected_column,
            "total_uploaded": self.total_rows,
            "valid_domains": self.valid_count,
            "duplicates_removed": self.duplicate_count,
            "invalid_records": self.invalid_count,
            "ready_for_scan": self.valid_count,
        }
