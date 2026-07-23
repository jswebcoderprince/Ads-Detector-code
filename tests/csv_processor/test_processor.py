from __future__ import annotations

import pytest

from src.csv_processor.exceptions import NoDomainColumnError, NoValidDomainsError
from src.csv_processor.processor import CSVProcessor


def _write_csv(tmp_path, rows: list[str], header: str = "domain") -> str:
    path = tmp_path / "domains.csv"
    path.write_text(header + "\n" + "\n".join(rows) + "\n")
    return str(path)


def test_process_cleans_duplicates_and_invalid_records(tmp_path) -> None:
    rows = [
        "https://www.example.com",
        "example.com",  # duplicate after normalization
        "http://test.com/page",
        "hello",  # invalid
        "",  # missing
        "12345",  # invalid
        "business.co.uk",
    ]
    file_path = _write_csv(tmp_path, rows)

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000)
    result = processor.process(file_path)

    assert result.detected_column == "domain"
    assert sorted(result.clean_domains) == ["business.co.uk", "example.com", "test.com"]
    assert result.duplicate_count == 1
    # The blank row is skipped entirely by the CSV parser (pandas'
    # skip_blank_lines default), matching CSV_PROCESSING_ENGINE.md s9
    # "Remove Empty Rows" -- it never becomes a counted row at all.
    assert result.invalid_count == 2  # hello, 12345
    assert result.total_rows == 6


def test_clean_domains_never_contains_invalid_or_duplicate_values(tmp_path) -> None:
    """The core separation requirement: clean output must never be
    contaminated by invalid or duplicate records, regardless of how messy
    the input is."""
    rows = ["example.com"] * 5 + ["not-a-domain", "", "12345"]
    file_path = _write_csv(tmp_path, rows)

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000)
    result = processor.process(file_path)

    assert result.clean_domains == ["example.com"]
    assert result.duplicate_count == 4
    # The blank row is skipped entirely by the CSV parser, not counted as
    # an invalid record -- see note in the test above.
    assert result.invalid_count == 2
    invalid_values = {record.original_value for record in result.invalid_records}
    assert "example.com" not in invalid_values


def test_raises_when_no_domain_column_found(tmp_path) -> None:
    path = tmp_path / "domains.csv"
    path.write_text("id,notes\n1,hello world\n2,another note\n")

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000)
    with pytest.raises(NoDomainColumnError):
        processor.process(str(path))


def test_raises_when_no_valid_domains_remain(tmp_path) -> None:
    rows = ["hello", "12345", "abc@domain.com", ""]
    file_path = _write_csv(tmp_path, rows)

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000)
    with pytest.raises(NoValidDomainsError):
        processor.process(file_path)


def test_handles_large_csv_via_streaming(tmp_path) -> None:
    # 12,000 unique domains across multiple chunks (chunk_size=5000).
    rows = [f"domain{i}.com" for i in range(12000)]
    file_path = _write_csv(tmp_path, rows)

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000, chunk_size=5000)
    result = processor.process(file_path)

    assert result.total_rows == 12000
    assert result.valid_count == 12000
    assert result.duplicate_count == 0


def test_report_matches_expected_shape(tmp_path) -> None:
    rows = ["example.com", "example.com", "hello"]
    file_path = _write_csv(tmp_path, rows)

    processor = CSVProcessor(max_file_size_mb=25, max_rows=100000)
    result = processor.process(file_path)
    report = result.report()

    assert report["total_uploaded"] == 3
    assert report["valid_domains"] == 1
    assert report["duplicates_removed"] == 1
    assert report["invalid_records"] == 1
    assert report["ready_for_scan"] == 1
