"""File-level validation for uploaded CSVs.

Per docs/CSV_PROCESSING_ENGINE.md Section 6 ("File Validation"): checks run
*before* any parsing -- extension, size, and basic readability. This keeps
file-safety concerns isolated from data-cleaning concerns (Section 9),
per the single-responsibility principle in docs/CODING_STANDARDS.md.
"""

from __future__ import annotations

from pathlib import Path

from src.csv_processor.exceptions import (
    EmptyFileError,
    FileTooLargeError,
    InvalidFileError,
)

ALLOWED_EXTENSION = ".csv"


def validate_file(file_path: str, max_file_size_mb: int) -> None:
    """Validate a file is a non-empty, appropriately-sized CSV.

    Raises:
        InvalidFileError: wrong extension or file does not exist.
        EmptyFileError: file has zero bytes.
        FileTooLargeError: file exceeds ``max_file_size_mb``.
    """
    path = Path(file_path)

    if not path.exists() or not path.is_file():
        raise InvalidFileError(
            "Unable to process this CSV file. Please upload a valid file."
        )

    if path.suffix.lower() != ALLOWED_EXTENSION:
        raise InvalidFileError(
            "Unsupported file format. Please upload a CSV file."
        )

    file_size_bytes = path.stat().st_size
    if file_size_bytes == 0:
        raise EmptyFileError("CSV file contains no data.")

    max_bytes = max_file_size_mb * 1024 * 1024
    if file_size_bytes > max_bytes:
        raise FileTooLargeError(
            f"File exceeds the maximum allowed size of {max_file_size_mb} MB."
        )
