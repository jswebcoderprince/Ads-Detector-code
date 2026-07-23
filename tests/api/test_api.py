"""FastAPI TestClient tests for the Phase 3 API layer.

Verifies the response envelope, validation errors, pagination, XSS-safe
note/tag handling, the star/notes/tags CRUD, and the scan lifecycle.
"""

from __future__ import annotations

import io

from src.database.repository import (
    DetectionRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    WebsiteRepository,
)

# --- Helpers ----------------------------------------------------------------


def assert_success(body: dict) -> dict:
    assert body["status"] == "success"
    assert "message" in body
    assert "data" in body
    return body["data"]


def assert_error(body: dict) -> None:
    assert body["status"] == "error"
    assert "message" in body
    assert "error_code" in body


def seed_scan_with_result(db, domain="shop.example", **result_kwargs) -> tuple[int, int]:
    scan = ScanSessionRepository(db).create(scan_name="Test", total_domains=1)
    website = WebsiteRepository(db).create(domain=domain)
    ScanResultRepository(db).create(
        website_id=website.id, scan_id=scan.id, ads_detected=True, **result_kwargs
    )
    return scan.id, website.id


# --- Envelope ---------------------------------------------------------------


def test_dashboard_returns_success_envelope(client, db) -> None:
    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = assert_success(resp.json())
    assert "total_websites_scanned" in data
    assert "confidence_distribution" in data


def test_not_found_returns_error_envelope(client) -> None:
    resp = client.get("/api/websites/9999")
    assert resp.status_code == 404
    body = resp.json()
    assert_error(body)
    assert body["error_code"] == "NOT_FOUND"


# --- Results & pagination ---------------------------------------------------


def test_list_results_pagination(client, db) -> None:
    scan = ScanSessionRepository(db).create(scan_name="P", total_domains=0)
    for i in range(5):
        w = WebsiteRepository(db).create(domain=f"site{i}.com")
        ScanResultRepository(db).create(
            website_id=w.id,
            scan_id=scan.id,
            ads_detected=True,
            prospect_score=50,
            confidence_level="Medium",
        )

    resp = client.get(f"/api/results?scan_id={scan.id}&page=1&limit=2")
    data = assert_success(resp.json())
    assert len(data["results"]) == 2
    assert data["total"] == 5
    assert data["total_pages"] == 3
    assert data["page"] == 1


def test_filter_results_returns_matching_count(client, db) -> None:
    scan = ScanSessionRepository(db).create(scan_name="F", total_domains=0)
    for domain, level in [("a.com", "High"), ("b.com", "High"), ("c.com", "Low")]:
        w = WebsiteRepository(db).create(domain=domain)
        ScanResultRepository(db).create(
            website_id=w.id, scan_id=scan.id, ads_detected=True, confidence_level=level
        )

    resp = client.post(
        "/api/results/filter",
        json={"scan_id": scan.id, "confidence_levels": ["High"]},
    )
    data = assert_success(resp.json())
    assert data["matching_results"] == 2
    assert data["total"] == 2


def test_filter_platform_and_semantics(client, db) -> None:
    scan = ScanSessionRepository(db).create(scan_name="AND", total_domains=0)
    both = WebsiteRepository(db).create(domain="both.com")
    one = WebsiteRepository(db).create(domain="one.com")
    for wid in (both.id, one.id):
        ScanResultRepository(db).create(website_id=wid, scan_id=scan.id, ads_detected=True)
    DetectionRepository(db).create(
        website_id=both.id, scan_id=scan.id, platform="Google Ads", evidence="[]", confidence=90
    )
    DetectionRepository(db).create(
        website_id=both.id, scan_id=scan.id, platform="Meta Pixel", evidence="[]", confidence=90
    )
    DetectionRepository(db).create(
        website_id=one.id, scan_id=scan.id, platform="Google Ads", evidence="[]", confidence=90
    )

    resp = client.post(
        "/api/results/filter",
        json={"scan_id": scan.id, "platforms": ["Google Ads", "Meta Pixel"]},
    )
    data = assert_success(resp.json())
    assert {r["domain"] for r in data["results"]} == {"both.com"}


# --- Validation errors ------------------------------------------------------


def test_filter_validation_error_envelope(client, db) -> None:
    # min_prospect_score out of range (>100) fails Pydantic validation.
    resp = client.post("/api/results/filter", json={"scan_id": 1, "min_prospect_score": 500})
    assert resp.status_code == 422
    assert_error(resp.json())
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


def test_missing_required_query_param(client) -> None:
    resp = client.get("/api/results")  # scan_id required
    assert resp.status_code == 422
    assert_error(resp.json())


def test_empty_note_rejected(client, db) -> None:
    _, website_id = seed_scan_with_result(db)
    resp = client.post(f"/api/websites/{website_id}/notes", json={"note_text": ""})
    assert resp.status_code == 422
    assert_error(resp.json())


# --- Website detail ---------------------------------------------------------


def test_website_detail_shape(client, db) -> None:
    scan_id, website_id = seed_scan_with_result(
        db,
        confidence_score=90,
        confidence_level="High",
        prospect_score=80,
        classification="Hot",
    )
    DetectionRepository(db).create(
        website_id=website_id,
        scan_id=scan_id,
        platform="Meta Pixel",
        evidence='[{"rule_id": "META_PIXEL_001", "matched_value": "fbq("}]',
        confidence=90,
    )
    data = assert_success(client.get(f"/api/websites/{website_id}").json())
    assert data["website"]["domain"] == "shop.example"
    assert data["latest_result"]["classification"] == "Hot"
    assert data["detections"][0]["platform"] == "Meta Pixel"
    assert data["detections"][0]["evidence"][0]["rule_id"] == "META_PIXEL_001"


# --- Star -------------------------------------------------------------------


def test_star_and_unstar(client, db) -> None:
    _, website_id = seed_scan_with_result(db)

    starred = assert_success(client.post(f"/api/websites/{website_id}/star").json())
    assert starred["is_starred"] is True

    unstarred = assert_success(client.delete(f"/api/websites/{website_id}/star").json())
    assert unstarred["is_starred"] is False


def test_star_nonexistent_website(client) -> None:
    resp = client.post("/api/websites/9999/star")
    assert resp.status_code == 404


# --- Notes CRUD -------------------------------------------------------------


def test_note_crud_lifecycle(client, db) -> None:
    _, website_id = seed_scan_with_result(db)

    created = assert_success(
        client.post(f"/api/websites/{website_id}/notes", json={"note_text": "Call them"}).json()
    )
    note_id = created["id"]
    assert created["note_text"] == "Call them"

    listed = assert_success(client.get(f"/api/websites/{website_id}/notes").json())
    assert len(listed) == 1

    updated = assert_success(
        client.put(f"/api/notes/{note_id}", json={"note_text": "Called, follow up"}).json()
    )
    assert updated["note_text"] == "Called, follow up"

    assert client.delete(f"/api/notes/{note_id}").status_code == 200
    assert assert_success(client.get(f"/api/websites/{website_id}/notes").json()) == []


# --- Tags CRUD --------------------------------------------------------------


def test_tag_crud_and_assignment(client, db) -> None:
    _, website_id = seed_scan_with_result(db)

    tag = assert_success(client.post("/api/tags", json={"tag_name": "Hot Lead"}).json())
    tag_id = tag["id"]

    assert_success(client.post(f"/api/websites/{website_id}/tags", json={"tag_id": tag_id}).json())
    assigned = assert_success(client.get(f"/api/websites/{website_id}/tags").json())
    assert {t["tag_name"] for t in assigned} == {"Hot Lead"}

    # Assigning again is idempotent (no duplicate, no error).
    client.post(f"/api/websites/{website_id}/tags", json={"tag_id": tag_id})
    again = assert_success(client.get(f"/api/websites/{website_id}/tags").json())
    assert len(again) == 1

    removed = assert_success(client.delete(f"/api/websites/{website_id}/tags/{tag_id}").json())
    assert removed == []


def test_duplicate_tag_name_conflict(client) -> None:
    client.post("/api/tags", json={"tag_name": "Unique"})
    resp = client.post("/api/tags", json={"tag_name": "Unique"})
    assert resp.status_code == 409
    assert_error(resp.json())


# --- XSS-safe note/tag handling ---------------------------------------------


def test_note_with_script_is_stored_and_returned_as_text(client, db) -> None:
    """A note containing markup is transported as literal JSON text, not HTML."""
    _, website_id = seed_scan_with_result(db)
    payload = "<script>alert('xss')</script>"

    created = assert_success(
        client.post(f"/api/websites/{website_id}/notes", json={"note_text": payload}).json()
    )
    # Returned verbatim as data (not stripped, not executed as markup)...
    assert created["note_text"] == payload

    resp = client.get(f"/api/websites/{website_id}/notes")
    # ...and the raw HTTP body is JSON-escaped, so the browser's JSON parser
    # (not its HTML parser) receives it -- no markup boundary is created.
    assert "<script>" not in resp.text
    assert "\\u003cscript\\u003e" in resp.text or "<\\/script>" in resp.text


def test_tag_with_markup_is_json_escaped(client) -> None:
    resp = client.post("/api/tags", json={"tag_name": "<b>bold</b>"})
    assert_success(resp.json())
    listed = client.get("/api/tags")
    assert "<b>bold</b>" not in listed.text  # JSON-escaped in the raw body


# --- Scan lifecycle ---------------------------------------------------------


def test_create_scan_from_csv_upload(client) -> None:
    csv = b"company,website\nAcme,acme.com\nGamma,gamma.com\n"
    resp = client.post(
        "/api/scans",
        data={"scan_name": "Upload Test"},
        files={"file": ("domains.csv", io.BytesIO(csv), "text/csv")},
    )
    data = assert_success(resp.json())
    assert data["queued_websites"] == 2
    assert isinstance(data["scan_id"], int)


def test_create_scan_rejects_bad_csv(client) -> None:
    # No domain column -> CSV engine raises -> 400 error envelope.
    bad = b"name,age\nAcme,10\n"
    resp = client.post(
        "/api/scans",
        data={"scan_name": "Bad"},
        files={"file": ("bad.csv", io.BytesIO(bad), "text/csv")},
    )
    assert resp.status_code == 400
    assert_error(resp.json())


def test_scan_start_stop_progress(client, db, launcher) -> None:
    scan = ScanSessionRepository(db).create(scan_name="Runme", total_domains=2)
    for i in range(2):
        w = WebsiteRepository(db).create(domain=f"d{i}.com")
        ScanQueueRepository(db).create(scan.id, w.id)

    # Start
    started = assert_success(client.post(f"/api/scans/{scan.id}/start").json())
    assert started["status"] == "processing"
    assert launcher.started == [scan.id]

    # Starting again while running -> conflict
    assert client.post(f"/api/scans/{scan.id}/start").status_code == 409

    # Progress reflects queue state
    progress = assert_success(client.get(f"/api/scans/{scan.id}/progress").json())
    assert progress["total"] == 2
    assert progress["remaining"] == 2
    assert progress["percent_complete"] == 0

    # Stop
    stopped = assert_success(client.post(f"/api/scans/{scan.id}/stop").json())
    assert stopped["status"] == "stopping"
    assert launcher.stopped == [scan.id]


def test_start_nonexistent_scan(client) -> None:
    assert client.post("/api/scans/9999/start").status_code == 404


def test_progress_nonexistent_scan(client) -> None:
    assert client.get("/api/scans/9999/progress").status_code == 404


# --- No-auth boundary (single-user local tool) ------------------------------


def test_endpoints_require_no_authentication(client, db) -> None:
    """By design there is no auth layer (single-user local tool); every
    endpoint is reachable without credentials. This documents that boundary
    so a future multi-user phase must consciously change it."""
    _, website_id = seed_scan_with_result(db)
    for method, path in [
        ("get", "/api/dashboard"),
        ("get", f"/api/websites/{website_id}"),
        ("get", "/api/tags"),
    ]:
        resp = getattr(client, method)(path)
        assert resp.status_code == 200  # no 401/403


# --- Tag filtering (FR-012) -------------------------------------------------


def test_filter_by_tag_via_api(client, db) -> None:
    from src.database.repository import TagRepository

    scan = ScanSessionRepository(db).create(scan_name="TagF", total_domains=0)
    tagged = WebsiteRepository(db).create(domain="tagged.com")
    plain = WebsiteRepository(db).create(domain="plain.com")
    for wid in (tagged.id, plain.id):
        ScanResultRepository(db).create(website_id=wid, scan_id=scan.id, ads_detected=True)
    tag = TagRepository(db).create("Hot Lead")
    TagRepository(db).assign_to_website(tagged.id, tag.id)

    resp = client.post("/api/results/filter", json={"scan_id": scan.id, "tag_ids": [tag.id]})
    data = assert_success(resp.json())
    assert {r["domain"] for r in data["results"]} == {"tagged.com"}
    assert data["matching_results"] == 1


# --- Export (FR-013 / FR-020) -----------------------------------------------


def test_export_returns_csv_download(client, db) -> None:
    scan = ScanSessionRepository(db).create(scan_name="Exp", total_domains=0)
    for d in ("a.com", "b.com"):
        w = WebsiteRepository(db).create(domain=d)
        ScanResultRepository(db).create(website_id=w.id, scan_id=scan.id, ads_detected=True)

    resp = client.post("/api/export", json={"scan_id": scan.id})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    assert ".csv" in resp.headers["content-disposition"]
    body = resp.text
    assert "domain" in body.splitlines()[0]  # header
    assert "a.com" in body and "b.com" in body


def test_export_honors_filter_via_api(client, db) -> None:
    from src.database.repository import TagRepository

    scan = ScanSessionRepository(db).create(scan_name="ExpF", total_domains=0)
    tagged = WebsiteRepository(db).create(domain="tagged.com")
    plain = WebsiteRepository(db).create(domain="plain.com")
    for wid in (tagged.id, plain.id):
        ScanResultRepository(db).create(website_id=wid, scan_id=scan.id, ads_detected=True)
    tag = TagRepository(db).create("Hot Lead")
    TagRepository(db).assign_to_website(tagged.id, tag.id)

    resp = client.post("/api/export", json={"scan_id": scan.id, "tag_ids": [tag.id]})
    body = resp.text
    assert "tagged.com" in body and "plain.com" not in body


def test_export_history_endpoint(client, db) -> None:
    scan = ScanSessionRepository(db).create(scan_name="Hist", total_domains=0)
    w = WebsiteRepository(db).create(domain="a.com")
    ScanResultRepository(db).create(website_id=w.id, scan_id=scan.id, ads_detected=True)

    client.post("/api/export", json={"scan_id": scan.id})  # generates history
    data = assert_success(client.get("/api/exports").json())
    assert len(data) == 1
    assert data[0]["export_type"] == "csv"
    assert data[0]["record_count"] == 1


# --- Scan history (FR-016) --------------------------------------------------


def _history_scan(db, website_id, name, *, prospect=None, classification=None, platforms=()):
    scan = ScanSessionRepository(db).create(scan_name=name, total_domains=1)
    ScanResultRepository(db).create(
        website_id=website_id,
        scan_id=scan.id,
        ads_detected=bool(platforms),
        prospect_score=prospect,
        classification=classification,
    )
    for p in platforms:
        DetectionRepository(db).create(
            website_id=website_id, scan_id=scan.id, platform=p, evidence="[]", confidence=90
        )
    return scan.id


def test_history_endpoint_envelope_and_order(client, db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    _history_scan(db, w.id, "First", prospect=60, classification="Warm", platforms=("Google Ads",))
    _history_scan(
        db,
        w.id,
        "Second",
        prospect=90,
        classification="Hot",
        platforms=("Google Ads", "Meta Pixel"),
    )

    resp = client.get(f"/api/websites/{w.id}/history")
    assert resp.status_code == 200
    data = assert_success(resp.json())
    assert data["domain"] == "x.com"
    assert [e["scan_name"] for e in data["entries"]] == ["Second", "First"]
    # Newest entry reports the added platform vs the prior scan.
    assert data["entries"][0]["change"]["added_platforms"] == ["Meta Pixel"]


def test_history_no_scans(client, db) -> None:
    w = WebsiteRepository(db).create(domain="never.com")
    data = assert_success(client.get(f"/api/websites/{w.id}/history").json())
    assert data["entries"] == []


def test_history_unknown_website_404(client) -> None:
    resp = client.get("/api/websites/9999/history")
    assert resp.status_code == 404
    assert_error(resp.json())


# --- Settings (FR-017) ------------------------------------------------------


def test_settings_list_endpoint(client) -> None:
    data = assert_success(client.get("/api/settings").json())
    keys = {s["key"] for s in data}
    assert "SCANNER_TIMEOUT_SECONDS" in keys
    assert "DETECTION_CONFIDENCE_HIGH_THRESHOLD" in keys
    # Structural/security keys are NOT exposed as configurable.
    assert "DATABASE_PATH" not in keys and "EXPORT_MAX_ROWS" not in keys


def test_settings_update_persists_and_reflects(client, db) -> None:
    resp = client.put("/api/settings", json={"key": "SCANNER_TIMEOUT_SECONDS", "value": 45})
    data = assert_success(resp.json())
    timeout = next(s for s in data if s["key"] == "SCANNER_TIMEOUT_SECONDS")
    assert timeout["value"] == 45
    assert timeout["source"] == "database"

    from src.database.repository import SettingRepository

    assert SettingRepository(db).get("SCANNER_TIMEOUT_SECONDS") == "45"


def test_settings_update_invalid_value_rejected(client) -> None:
    resp = client.put("/api/settings", json={"key": "SCANNER_TIMEOUT_SECONDS", "value": -5})
    assert resp.status_code == 400
    assert_error(resp.json())


def test_settings_update_non_overridable_key_rejected(client) -> None:
    resp = client.put("/api/settings", json={"key": "DATABASE_PATH", "value": 1})
    assert resp.status_code == 400
    assert_error(resp.json())


def test_settings_threshold_ordering_enforced_via_api(client) -> None:
    # Medium above High must be rejected (default high=80).
    resp = client.put(
        "/api/settings", json={"key": "DETECTION_CONFIDENCE_MEDIUM_THRESHOLD", "value": 85}
    )
    assert resp.status_code == 400
    assert_error(resp.json())


# --- Database backup (FR-009 AC-006) ----------------------------------------


def _backup_client(db, tmp_path):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from src.api.app import create_app
    from src.core.config import load_config
    from tests.api.conftest import FakeLauncher

    cfg = replace(load_config(), database_backup_dir=str(tmp_path / "backups"))
    return TestClient(create_app(db=db, config=cfg, scan_launcher=FakeLauncher(db)))


def test_backup_endpoint_creates_backup(db, tmp_path) -> None:
    WebsiteRepository(db).create(domain="example.com")
    client = _backup_client(db, tmp_path)

    data = assert_success(client.post("/api/backup").json())
    assert data["file_name"].endswith(".db")
    assert data["size_bytes"] > 0
    from pathlib import Path

    assert Path(data["path"]).exists()


def test_backup_list_endpoint(db, tmp_path) -> None:
    client = _backup_client(db, tmp_path)
    client.post("/api/backup")
    client.post("/api/backup")
    data = assert_success(client.get("/api/backups").json())
    assert len(data) == 2


def test_backup_invalid_destination_returns_400(db, tmp_path) -> None:
    # Point the backup dir at an existing FILE so it cannot be a directory.
    (tmp_path / "backups").write_text("not a dir")
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from src.api.app import create_app
    from src.core.config import load_config
    from tests.api.conftest import FakeLauncher

    cfg = replace(load_config(), database_backup_dir=str(tmp_path / "backups"))
    client = TestClient(create_app(db=db, config=cfg, scan_launcher=FakeLauncher(db)))

    resp = client.post("/api/backup")
    assert resp.status_code == 400
    assert_error(resp.json())
