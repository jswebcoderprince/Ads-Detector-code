from __future__ import annotations

import pytest

from src.csv_processor.exceptions import (
    EmptyFileError,
    FileTooLargeError,
    InvalidFileError,
)
from src.csv_processor.file_validator import validate_file


def test_rejects_missing_file(tmp_path) -> None:
    with pytest.raises(InvalidFileError):
        validate_file(str(tmp_path / "missing.csv"), max_file_size_mb=25)


def test_rejects_wrong_extension(tmp_path) -> None:
    bad_file = tmp_path / "image.png"
    bad_file.write_bytes(b"not a csv")
    with pytest.raises(InvalidFileError):
        validate_file(str(bad_file), max_file_size_mb=25)


def test_rejects_empty_file(tmp_path) -> None:
    empty_file = tmp_path / "empty.csv"
    empty_file.write_text("")
    with pytest.raises(EmptyFileError):
        validate_file(str(empty_file), max_file_size_mb=25)


def test_rejects_oversized_file(tmp_path) -> None:
    big_file = tmp_path / "big.csv"
    big_file.write_text("domain\n" + "example.com\n" * 10)
    with pytest.raises(FileTooLargeError):
        validate_file(str(big_file), max_file_size_mb=0)


def test_accepts_valid_csv(tmp_path) -> None:
    good_file = tmp_path / "domains.csv"
    good_file.write_text("domain\nexample.com\n")
    validate_file(str(good_file), max_file_size_mb=25)  # should not raise
