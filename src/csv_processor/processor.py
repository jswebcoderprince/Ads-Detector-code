"""CSV Processing Engine orchestration.

Implements the pipeline from docs/CSV_PROCESSING_ENGINE.md Section 3
("Processing Architecture"):

    File Validator -> CSV Parser -> Data Cleaner -> Domain Processor -> Scan Queue

This module covers everything up to (not including) the Scan Queue
hand-off, which lives in session_builder.py to keep CSV processing and
database persistence as separate concerns, per docs/CODING_STANDARDS.md
("Single Responsibility").

Large-file handling (Section 16): CSV rows are streamed chunk-by-chunk via
parser.read_chunks rather than loaded fully into memory, so memory use
stays bounded regardless of total file size. A running set tracks seen
domains across chunks for duplicate detection.
"""

from __future__ import annotations

from src.csv_processor import column_detector
from src.csv_processor.exceptions import (
    NoDomainColumnError,
    NoValidDomainsError,
)
from src.csv_processor.file_validator import validate_file
from src.csv_processor.models import InvalidRecord, ProcessingResult
from src.csv_processor.normalizer import is_valid_domain, normalize_domain
from src.csv_processor.parser import read_chunks, read_header
from src.utils.logger import get_logger, log_with_context
import logging

logger = get_logger("csv_processor")


class CSVProcessor:
    """Runs uploaded CSV files through validation, cleaning, and normalization."""

    def __init__(self, max_file_size_mb: int, max_rows: int, chunk_size: int = 5000) -> None:
        self._max_file_size_mb = max_file_size_mb
        self._max_rows = max_rows
        self._chunk_size = chunk_size

    def process(self, file_path: str) -> ProcessingResult:
        """Run the full pipeline and return a strictly-separated result.

        Raises:
            InvalidFileError, EmptyFileError, FileTooLargeError: file-level
                failures (see file_validator.py).
            NoDomainColumnError: no column could be identified as domains.
            NoValidDomainsError: file parsed, but zero valid domains remained
                after cleaning.
        """
        validate_file(file_path, self._max_file_size_mb)

        columns = read_header(file_path)
        detected_column = column_detector.detect_column_by_name(columns)

        seen_domains: set[str] = set()
        clean_domains: list[str] = []
        invalid_records: list[InvalidRecord] = []
        duplicate_count = 0
        total_rows = 0
        content_detection_attempted = False

        for chunk in read_chunks(file_path, chunk_size=self._chunk_size):
            total_rows += len(chunk)

            if total_rows > self._max_rows:
                log_with_context(
                    logger, logging.WARNING,
                    "csv row count exceeds configured maximum",
                    file=file_path, max_rows=self._max_rows,
                )
                break

            if detected_column is None and not content_detection_attempted:
                detected_column = column_detector.detect_column_by_content(chunk)
                content_detection_attempted = True

            if detected_column is None:
                # No name match and content scan found nothing on the first
                # chunk either -- fail fast rather than reading the whole file.
                raise NoDomainColumnError(
                    "Unable to find website domain information. "
                    "Please upload a CSV containing website URLs."
                )

            for raw_value in chunk[detected_column]:
                if raw_value is None or (isinstance(raw_value, float)):
                    invalid_records.append(
                        InvalidRecord(original_value="", reason="Missing value")
                    )
                    continue

                normalized = normalize_domain(str(raw_value))
                if not normalized:
                    invalid_records.append(
                        InvalidRecord(original_value=str(raw_value), reason="Empty value")
                    )
                    continue

                if not is_valid_domain(normalized):
                    invalid_records.append(
                        InvalidRecord(
                            original_value=str(raw_value), reason="Invalid domain"
                        )
                    )
                    continue

                if normalized in seen_domains:
                    duplicate_count += 1
                    continue

                seen_domains.add(normalized)
                clean_domains.append(normalized)

        if detected_column is None:
            raise NoDomainColumnError(
                "Unable to find website domain information. "
                "Please upload a CSV containing website URLs."
            )

        if not clean_domains:
            raise NoValidDomainsError("No valid domains found.")

        result = ProcessingResult(
            source_file_name=file_path,
            detected_column=detected_column,
            total_rows=total_rows,
            clean_domains=clean_domains,
            invalid_records=invalid_records,
            duplicate_count=duplicate_count,
        )

        log_with_context(
            logger, logging.INFO, "csv upload validated",
            file=file_path, **result.report(),
        )

        return result
