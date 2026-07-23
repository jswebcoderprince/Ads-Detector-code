"""Typed data classes mirroring each table in schema.py.

Per docs/CODING_STANDARDS.md ("Type Safety"): data structures passed
between modules should be explicit data classes rather than untyped
dictionaries. Each model provides ``from_row`` to build itself from a
``sqlite3.Row`` and ``to_dict`` for serialization (e.g. export, logging
context).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, asdict
from typing import Any, Optional


@dataclass
class ScanSession:
    id: Optional[int]
    scan_name: str
    total_domains: int
    completed_domains: int
    failed_domains: int
    status: str
    created_at: Optional[str]
    completed_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ScanSession":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Website:
    id: Optional[int]
    domain: str
    url: Optional[str]
    created_at: Optional[str]
    is_starred: bool = False
    starred_at: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Website":
        data = {k: row[k] for k in row.keys()}
        if "is_starred" in data:
            data["is_starred"] = bool(data["is_starred"])
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanQueueItem:
    id: Optional[int]
    scan_id: int
    website_id: int
    status: str
    started_at: Optional[str]
    completed_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ScanQueueItem":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanResult:
    id: Optional[int]
    website_id: int
    scan_id: int
    ads_detected: bool
    confidence_score: Optional[int]
    prospect_score: Optional[int]
    error_message: Optional[str]
    duration_ms: Optional[int]
    created_at: Optional[str]
    confidence_level: Optional[str] = None
    classification: Optional[str] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ScanResult":
        data = {k: row[k] for k in row.keys()}
        data["ads_detected"] = bool(data["ads_detected"])
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Detection:
    id: Optional[int]
    website_id: int
    scan_id: Optional[int]
    platform: str
    evidence: str
    confidence: Optional[int]
    detected_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Detection":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanArtifact:
    """Raw captured signals for one website in one scan.

    ``html`` is stored zlib-compressed as a BLOB; the list/dict fields are
    stored as JSON text. ``ScanArtifactRepository`` handles the
    (de)compression and (de)serialization, so callers work with a plain
    decompressed string and Python lists/dicts.
    """

    id: Optional[int]
    scan_id: int
    website_id: int
    final_url: Optional[str]
    status_code: Optional[int]
    load_time_ms: Optional[int]
    html: str
    script_urls: list[str]
    inline_scripts: list[str]
    request_urls: list[str]
    cookie_names: list[str]
    response_headers: dict[str, str]
    created_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Note:
    id: Optional[int]
    website_id: int
    note_text: str
    created_at: Optional[str]
    updated_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Note":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Tag:
    id: Optional[int]
    tag_name: str
    created_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Tag":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WebsiteTag:
    id: Optional[int]
    website_id: int
    tag_id: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "WebsiteTag":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Export:
    id: Optional[int]
    file_name: str
    export_type: str
    record_count: int
    created_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Export":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Notification:
    id: Optional[int]
    title: str
    message: str
    type: str
    is_read: bool
    created_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Notification":
        data = {k: row[k] for k in row.keys()}
        data["is_read"] = bool(data["is_read"])
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Setting:
    id: Optional[int]
    setting_name: str
    setting_value: Optional[str]
    updated_at: Optional[str]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Setting":
        return cls(**{k: row[k] for k in row.keys()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
