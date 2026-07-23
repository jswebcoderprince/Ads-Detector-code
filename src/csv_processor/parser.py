"""Streaming CSV parsing.

Per docs/CSV_PROCESSING_ENGINE.md Section 16 ("Performance Requirements":
100,000+ domains, streaming processing, memory optimization), files are
read in chunks rather than loaded entirely into memory.
"""

from __future__ import annotations

from typing import Iterator

import pandas as pd

from src.csv_processor.exceptions import EmptyFileError, InvalidFileError

DEFAULT_CHUNK_SIZE = 5000


def read_header(file_path: str) -> list[str]:
    """Return the column names of the CSV without loading any data rows."""
    try:
        header_df = pd.read_csv(file_path, nrows=0)
    except pd.errors.EmptyDataError as exc:
        raise EmptyFileError("CSV file contains no data.") from exc
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise InvalidFileError(
            "Unable to process this CSV file. Please upload a valid file."
        ) from exc

    if len(header_df.columns) == 0:
        raise EmptyFileError("CSV file contains no data.")

    return list(header_df.columns)


def read_chunks(
    file_path: str, chunk_size: int = DEFAULT_CHUNK_SIZE
) -> Iterator[pd.DataFrame]:
    """Yield the CSV as a sequence of DataFrame chunks.

    Raises:
        EmptyFileError: file has a header but zero data rows.
        InvalidFileError: file is corrupted or unreadable as CSV.
    """
    try:
        reader = pd.read_csv(
            file_path,
            chunksize=chunk_size,
            dtype=str,
            keep_default_na=False,
            na_values=[""],
        )
        yielded_any = False
        for chunk in reader:
            yielded_any = True
            yield chunk
        if not yielded_any:
            raise EmptyFileError("CSV file contains no data.")
    except pd.errors.EmptyDataError as exc:
        raise EmptyFileError("CSV file contains no data.") from exc
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise InvalidFileError(
            "Unable to process this CSV file. Please upload a valid file."
        ) from exc
