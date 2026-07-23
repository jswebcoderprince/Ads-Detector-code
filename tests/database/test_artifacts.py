"""Tests for ScanArtifactRepository (A1 -- raw artifact persistence)."""

from __future__ import annotations

import zlib

import pytest

from src.database.connection import Database
from src.database.models import ScanArtifact
from src.database.repository import (
    RepositoryError,
    ScanArtifactRepository,
    ScanSessionRepository,
    WebsiteRepository,
)


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "artifacts.db"))
    database.initialize()
    return database


@pytest.fixture()
def scan_and_website(db: Database) -> tuple[int, int]:
    scan_id = ScanSessionRepository(db).create(scan_name="T", total_domains=1).id
    website_id = WebsiteRepository(db).create(domain="example.com").id
    return scan_id, website_id  # type: ignore[return-value]


def make_artifact(scan_id: int, website_id: int, **overrides) -> ScanArtifact:
    data = dict(
        id=None,
        scan_id=scan_id,
        website_id=website_id,
        final_url="https://example.com/",
        status_code=200,
        load_time_ms=850,
        html="<html><body>Hello &amp; welcome — café</body></html>",
        script_urls=["https://example.com/app.js"],
        inline_scripts=["fbq('init','1');"],
        request_urls=["https://www.facebook.com/tr?id=1"],
        cookie_names=["_fbp", "_ga"],
        response_headers={"content-type": "text/html", "server": "nginx"},
    )
    data.update(overrides)
    return ScanArtifact(**data)


def test_round_trip_preserves_all_fields(db: Database, scan_and_website) -> None:
    scan_id, website_id = scan_and_website
    repo = ScanArtifactRepository(db)

    original = make_artifact(scan_id, website_id)
    repo.upsert(original)
    fetched = repo.get_for_website_in_scan(scan_id, website_id)

    assert fetched is not None
    assert fetched.html == original.html  # incl. unicode and entities
    assert fetched.script_urls == original.script_urls
    assert fetched.inline_scripts == original.inline_scripts
    assert fetched.request_urls == original.request_urls
    assert fetched.cookie_names == original.cookie_names
    assert fetched.response_headers == original.response_headers
    assert fetched.status_code == 200
    assert fetched.final_url == "https://example.com/"


def test_html_is_stored_compressed(db: Database, scan_and_website) -> None:
    """The BLOB on disk must be zlib data, not the raw HTML text."""
    scan_id, website_id = scan_and_website
    html = "<html>" + ("x" * 10_000) + "</html>"
    ScanArtifactRepository(db).upsert(make_artifact(scan_id, website_id, html=html))

    with db.connect() as conn:
        raw = conn.execute(
            "SELECT html FROM scan_artifacts WHERE scan_id = ? AND website_id = ?",
            (scan_id, website_id),
        ).fetchone()["html"]

    assert isinstance(raw, (bytes, memoryview))
    stored = bytes(raw)
    assert stored != html.encode("utf-8")
    assert zlib.decompress(stored).decode("utf-8") == html
    assert len(stored) < len(html)  # actually smaller


def test_upsert_replaces_on_same_scan_and_website(db: Database, scan_and_website) -> None:
    scan_id, website_id = scan_and_website
    repo = ScanArtifactRepository(db)

    repo.upsert(make_artifact(scan_id, website_id, status_code=200))
    repo.upsert(make_artifact(scan_id, website_id, status_code=500, html="<html>changed</html>"))

    fetched = repo.get_for_website_in_scan(scan_id, website_id)
    assert fetched is not None
    assert fetched.status_code == 500
    assert fetched.html == "<html>changed</html>"

    with db.connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM scan_artifacts WHERE scan_id = ? AND website_id = ?",
            (scan_id, website_id),
        ).fetchone()["n"]
    assert count == 1  # replaced, not duplicated


def test_missing_artifact_returns_none(db: Database, scan_and_website) -> None:
    scan_id, website_id = scan_and_website
    assert ScanArtifactRepository(db).get_for_website_in_scan(scan_id, website_id) is None


def test_empty_html_round_trips_as_empty_string(db: Database, scan_and_website) -> None:
    scan_id, website_id = scan_and_website
    repo = ScanArtifactRepository(db)
    repo.upsert(make_artifact(scan_id, website_id, html=""))

    fetched = repo.get_for_website_in_scan(scan_id, website_id)
    assert fetched is not None
    assert fetched.html == ""


def test_foreign_key_enforced(db: Database) -> None:
    with pytest.raises(RepositoryError):
        ScanArtifactRepository(db).upsert(make_artifact(9999, 9999))


def test_same_website_two_scans_coexist(db: Database, scan_and_website) -> None:
    scan_a, website_id = scan_and_website
    scan_b = ScanSessionRepository(db).create(scan_name="B", total_domains=1).id
    repo = ScanArtifactRepository(db)

    repo.upsert(make_artifact(scan_a, website_id, html="<html>a</html>"))
    repo.upsert(make_artifact(scan_b, website_id, html="<html>b</html>"))  # type: ignore[arg-type]

    assert repo.get_for_website_in_scan(scan_a, website_id).html == "<html>a</html>"
    assert repo.get_for_website_in_scan(scan_b, website_id).html == "<html>b</html>"  # type: ignore[arg-type]
