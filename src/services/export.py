"""Export service (FR-013 Export System, FR-020 Download Results).

Serializes a filtered result set to CSV and records the export in the existing
``exports`` table. Design decisions (PHASE4_DECISIONS.md):

  - D4-1/D4-2: the export always reflects the *active filter*. It runs the same
    ``ResultFilter`` through ``ResultQueryService`` that the results table uses
    (via ``all_rows``), so an export can never disagree with what the user sees
    (FR-012 AC-004). It never exports the whole scan unless the filter is empty.
  - D4-3: reuses the existing ``exports`` table / ``ExportRepository`` (no new
    table, no migration).

Notes and tags are included per row (FR-015 AC-005). CSV cells that begin with a
formula-trigger character are neutralized to prevent CSV injection when the file
is opened in a spreadsheet application.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from src.database.connection import Database
from src.database.repository import ExportRepository, NoteRepository, TagRepository
from src.services.result_query import ResultFilter, ResultQueryService
from src.utils.logger import get_logger, log_with_context
import logging

logger = get_logger("services")

EXPORT_COLUMNS = [
    "domain",
    "ads_detected",
    "platforms",
    "confidence_level",
    "confidence_score",
    "prospect_score",
    "classification",
    "starred",
    "tags",
    "notes",
]

# Leading characters a spreadsheet may interpret as the start of a formula.
_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize(value: str) -> str:
    """Neutralize CSV/formula injection by prefixing a risky leading char.

    A cell like ``=HYPERLINK(...)`` or ``-2+3`` is executed by Excel/Sheets on
    open; prefixing a single quote makes it a literal string. The CSV writer
    still handles comma/quote escaping separately.
    """
    if value and value[0] in _INJECTION_PREFIXES:
        return "'" + value
    return value


@dataclass
class ExportResult:
    filename: str
    csv_text: str
    record_count: int
    truncated: bool  # True if the row cap (EXPORT_MAX_ROWS) was hit


class ExportService:
    """Builds a CSV export for a filtered result set."""

    def __init__(self, db: Database, max_rows: int) -> None:
        self._db = db
        self._max_rows = max_rows
        self._query = ResultQueryService(db)
        self._tags = TagRepository(db)
        self._notes = NoteRepository(db)
        self._exports = ExportRepository(db)

    def export_csv(self, result_filter: ResultFilter, record_history: bool = True) -> ExportResult:
        total = self._query.count(result_filter)
        rows = self._query.all_rows(result_filter, limit=self._max_rows)
        truncated = total > len(rows)

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(EXPORT_COLUMNS)

        for row in rows:
            tags = "; ".join(t.tag_name for t in self._tags.list_for_website(row.website_id))
            notes = " | ".join(n.note_text for n in self._notes.list_by_website(row.website_id))
            writer.writerow(
                [
                    _sanitize(row.domain),
                    "yes" if row.ads_detected else "no",
                    _sanitize("; ".join(row.platforms)),
                    row.confidence_level or "",
                    "" if row.confidence_score is None else row.confidence_score,
                    "" if row.prospect_score is None else row.prospect_score,
                    row.classification or "",
                    "yes" if row.is_starred else "no",
                    _sanitize(tags),
                    _sanitize(notes),
                ]
            )

        csv_text = buffer.getvalue()
        filename = f"ads-detector-export-scan{result_filter.scan_id}.csv"

        if record_history:
            self._exports.create(file_name=filename, export_type="csv", record_count=len(rows))

        log_with_context(
            logger,
            logging.INFO,
            "export generated",
            scan_id=result_filter.scan_id,
            record_count=len(rows),
            truncated=truncated,
        )
        return ExportResult(
            filename=filename, csv_text=csv_text, record_count=len(rows), truncated=truncated
        )
