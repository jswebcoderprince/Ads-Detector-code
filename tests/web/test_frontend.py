"""Frontend (HTML) tests for the Stage B HTMX UI.

These render the real templates through the full app and assert on the HTML,
covering each of the six pages plus the key HTMX fragments, autoescaping
(XSS), and the CSV upload flow.
"""

from __future__ import annotations

import io

from src.database.repository import (
    DetectionRepository,
    NoteRepository,
    ScanQueueRepository,
    ScanResultRepository,
    ScanSessionRepository,
    StarRepository,
    TagRepository,
    WebsiteRepository,
)


def make_scan(db, name="Campaign"):
    return ScanSessionRepository(db).create(scan_name=name, total_domains=0).id


def seed_result(db, scan_id, domain, **kw):
    w = WebsiteRepository(db).create(domain=domain)
    ScanResultRepository(db).create(website_id=w.id, scan_id=scan_id, ads_detected=True, **kw)
    return w.id


# --- Base layout / nav ------------------------------------------------------


def test_home_redirects_to_dashboard(client) -> None:
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/dashboard"


def test_base_layout_has_nav_and_local_htmx(client) -> None:
    html = client.get("/dashboard").text
    assert "Ads Detector" in html
    assert 'href="/dashboard"' in html
    assert 'href="/upload"' in html
    # HTMX is vendored locally, not from a CDN.
    assert "/static/js/htmx.min.js" in html
    assert "unpkg.com" not in html and "cdn." not in html


def test_static_css_and_htmx_served(client) -> None:
    assert client.get("/static/css/app.css").status_code == 200
    js = client.get("/static/js/htmx.min.js")
    assert js.status_code == 200
    assert len(js.content) > 1000


# --- Dashboard --------------------------------------------------------------


def test_dashboard_renders_cards_and_breakdowns(client, db) -> None:
    scan = make_scan(db, "Alpha")
    seed_result(
        db, scan, "hot.com", confidence_level="High", classification="Hot", prospect_score=90
    )
    seed_result(
        db, scan, "warm.com", confidence_level="Medium", classification="Warm", prospect_score=60
    )
    DetectionRepository(db).create(
        website_id=WebsiteRepository(db).get_by_domain("hot.com").id,
        scan_id=scan,
        platform="Google Ads",
        evidence="[]",
        confidence=90,
    )

    html = client.get("/dashboard").text
    assert "Websites scanned" in html
    assert "Hot prospects" in html
    assert "Confidence" in html and "Prospects" in html
    assert "Detection statistics" in html
    assert "Google Ads" in html
    assert "Alpha" in html  # recent scans


def test_empty_dashboard_prompts_upload(client) -> None:
    html = client.get("/dashboard").text
    assert "No scan history available" in html


# --- Upload -----------------------------------------------------------------


def test_upload_form_renders(client) -> None:
    html = client.get("/upload").text
    assert "Upload domains" in html
    assert 'name="scan_name"' in html
    assert 'type="file"' in html


def test_upload_creates_scan_and_redirects(client) -> None:
    csv = b"company,website\nAcme,acme.com\nBeta,beta.com\n"
    resp = client.post(
        "/upload",
        data={"scan_name": "Uploaded"},
        files={"file": ("d.csv", io.BytesIO(csv), "text/csv")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "/scans/" in resp.headers["location"]
    assert "/progress" in resp.headers["location"]


def test_upload_invalid_csv_shows_error(client) -> None:
    bad = b"name,age\nAcme,10\n"
    resp = client.post(
        "/upload",
        data={"scan_name": "Bad"},
        files={"file": ("bad.csv", io.BytesIO(bad), "text/csv")},
    )
    assert resp.status_code == 200
    assert "flash error" in resp.text


# --- Scan progress ----------------------------------------------------------


def test_scan_progress_page_and_fragment(client, db) -> None:
    scan = make_scan(db, "Running")
    for i in range(3):
        w = WebsiteRepository(db).create(domain=f"d{i}.com")
        ScanQueueRepository(db).create(scan, w.id)
    ScanSessionRepository(db).update_status(scan, status="processing")

    page = client.get(f"/scans/{scan}/progress").text
    assert "Scan progress" in page
    assert "Completed" in page and "Failed" in page and "Blocked" in page

    # Fragment polls while unfinished.
    frag = client.get(f"/fragments/scans/{scan}/progress").text
    assert "hx-trigger=" in frag and "every 2s" in frag


def test_progress_fragment_stops_polling_when_done(client, db) -> None:
    scan = make_scan(db, "Done")
    w = WebsiteRepository(db).create(domain="d.com")
    q = ScanQueueRepository(db)
    q.create(scan, w.id)
    item = q.list_by_scan(scan)[0]
    q.update_status(item.id, "completed")

    frag = client.get(f"/fragments/scans/{scan}/progress").text
    assert "every 2s" not in frag  # finished -> no more polling
    assert "View results" in frag


def test_progress_unknown_scan_404(client) -> None:
    assert client.get("/scans/9999/progress").status_code == 404


# --- Results ----------------------------------------------------------------


def test_results_page_lists_rows(client, db) -> None:
    scan = make_scan(db, "Results")
    seed_result(
        db, scan, "shop.com", confidence_level="High", classification="Hot", prospect_score=88
    )
    html = client.get(f"/results?scan_id={scan}").text
    assert "shop.com" in html
    assert "Matching results" in html
    assert 'name="search"' in html  # filter form present


def test_results_fragment_filters(client, db) -> None:
    scan = make_scan(db, "Filter")
    seed_result(db, scan, "high.com", confidence_level="High")
    seed_result(db, scan, "low.com", confidence_level="Low")

    frag = client.get(f"/fragments/results?scan_id={scan}&confidence=High").text
    assert "high.com" in frag
    assert "low.com" not in frag


def test_results_fragment_search(client, db) -> None:
    scan = make_scan(db, "Search")
    seed_result(db, scan, "roofing.com")
    seed_result(db, scan, "plumbing.com")
    frag = client.get(f"/fragments/results?scan_id={scan}&search=roof").text
    assert "roofing.com" in frag and "plumbing.com" not in frag


def test_results_no_matches_message(client, db) -> None:
    scan = make_scan(db, "Empty")
    seed_result(db, scan, "x.com", confidence_level="Low")
    frag = client.get(f"/fragments/results?scan_id={scan}&confidence=High").text
    assert "No websites match your selected filters" in frag


# --- Star toggle ------------------------------------------------------------


def test_star_toggle_fragment(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "star.com")

    on = client.post(f"/fragments/websites/{wid}/star").text
    assert "★" in on
    assert StarRepository(db).is_starred(wid) is True

    off = client.post(f"/fragments/websites/{wid}/star").text
    assert "☆" in off
    assert StarRepository(db).is_starred(wid) is False


# --- Domain detail ----------------------------------------------------------


def test_domain_detail_shows_evidence_and_artifacts(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(
        db, scan, "detail.com", confidence_level="High", classification="Hot", prospect_score=85
    )
    DetectionRepository(db).create(
        website_id=wid,
        scan_id=scan,
        platform="Meta Pixel",
        evidence='[{"type":"network","matched_value":"facebook.com/tr"}]',
        confidence=92,
    )
    html = client.get(f"/websites/{wid}").text
    assert "detail.com" in html
    assert "Meta Pixel" in html
    assert "facebook.com/tr" in html  # evidence rendered
    assert "Notes" in html and "Tags" in html


def test_domain_detail_unknown_404(client) -> None:
    assert client.get("/websites/9999").status_code == 404


# --- Notes fragment ---------------------------------------------------------


def test_add_and_delete_note_fragment(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")

    added = client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "Follow up"}).text
    assert "Follow up" in added
    note_id = NoteRepository(db).list_by_website(wid)[0].id

    after_delete = client.post(f"/fragments/websites/{wid}/notes/{note_id}/delete").text
    assert "No notes yet" in after_delete


# --- Tags fragment ----------------------------------------------------------


def test_add_and_remove_tag_fragment(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "tag.com")

    added = client.post(f"/fragments/websites/{wid}/tags", data={"tag_name": "Hot Lead"}).text
    assert "Hot Lead" in added
    tag_id = TagRepository(db).get_by_name("Hot Lead").id

    removed = client.post(f"/fragments/websites/{wid}/tags/{tag_id}/remove").text
    assert "No tags yet" in removed


# --- XSS / autoescaping -----------------------------------------------------


def test_note_markup_is_escaped_in_html(client, db) -> None:
    """A note containing a script tag must render escaped, never as live markup."""
    scan = make_scan(db)
    wid = seed_result(db, scan, "xss.com")

    resp = client.post(
        f"/fragments/websites/{wid}/notes", data={"note_text": "<script>alert(1)</script>"}
    )
    body = resp.text
    assert "<script>alert(1)</script>" not in body  # not raw markup
    assert "&lt;script&gt;" in body  # Jinja2 autoescaped it


def test_tag_markup_is_escaped_in_html(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "xss2.com")
    resp = client.post(f"/fragments/websites/{wid}/tags", data={"tag_name": "<b>x</b>"})
    assert "<b>x</b>" not in resp.text
    assert "&lt;b&gt;" in resp.text


# ============================================================================
# Polish pass: Start Scan button + states, filter persistence
# ============================================================================


def _queue(db, scan_id, n):
    ids = []
    for i in range(n):
        w = WebsiteRepository(db).create(domain=f"q{scan_id}-{i}.com")
        ScanQueueRepository(db).create(scan_id, w.id)
        ids.append(ScanQueueRepository(db).list_by_scan(scan_id)[-1].id)
    return ids


# --- Item 1: Start Scan button + states -------------------------------------


def test_pending_scan_shows_start_button_and_no_polling(client, db) -> None:
    scan = make_scan(db, "Ready")
    _queue(db, scan, 3)
    html = client.get(f"/scans/{scan}/progress").text
    assert "Start scan" in html
    assert "Pending" in html
    assert "every 2s" not in html  # not polling until started


def test_start_button_starts_scan_and_begins_polling(client, db, launcher) -> None:
    scan = make_scan(db, "GoScan")
    _queue(db, scan, 2)

    frag = client.post(f"/fragments/scans/{scan}/start").text
    assert launcher.started == [scan]  # existing launcher mechanism used
    assert "Running" in frag
    assert "every 2s" in frag  # now polling
    assert "Start scan" not in frag  # button gone


def test_completed_scan_state(client, db) -> None:
    scan = make_scan(db, "Fin")
    ScanSessionRepository(db).update_status(
        scan, status="completed", completed_domains=2, failed_domains=0
    )
    ids = _queue(db, scan, 2)
    q = ScanQueueRepository(db)
    for i in ids:
        q.update_status(i, "completed")

    html = client.get(f"/scans/{scan}/progress").text
    assert "Completed" in html
    assert "View results" in html
    assert "Start scan" not in html
    assert "every 2s" not in html


def test_failed_scan_state(client, db) -> None:
    """A finished scan where every item failed reads as Failed, not Completed."""
    scan = make_scan(db, "AllFail")
    ScanSessionRepository(db).update_status(scan, status="completed")
    ids = _queue(db, scan, 2)
    q = ScanQueueRepository(db)
    for i in ids:
        q.update_status(i, "failed")

    html = client.get(f"/scans/{scan}/progress").text
    assert "Failed" in html
    assert "every 2s" not in html


def test_start_unknown_scan_404(client) -> None:
    assert client.post("/fragments/scans/9999/start").status_code == 404


# --- Item 3: filter persistence ---------------------------------------------


def test_pagination_preserves_active_filter(client, db) -> None:
    """Server combines page + filter, so an included filter survives paging."""
    scan = make_scan(db, "Paged")
    for i in range(30):
        seed_result(db, scan, f"high{i}.com", confidence_level="High")
    for i in range(5):
        seed_result(db, scan, f"low{i}.com", confidence_level="Low")

    p1 = client.get(f"/fragments/results?scan_id={scan}&confidence=High&page=1").text
    p2 = client.get(f"/fragments/results?scan_id={scan}&confidence=High&page=2").text
    # 30 High rows / page_size 25 -> page 2 has the remaining 5, still no Low.
    assert "Matching results: <strong>30</strong>" in p1
    assert "low" not in p2  # filter preserved on page 2
    assert "Page 2 of 2" in p2


def test_results_fragment_sets_push_url_with_filters(client, db) -> None:
    scan = make_scan(db, "Push")
    seed_result(db, scan, "a.com", confidence_level="High")
    resp = client.get(f"/fragments/results?scan_id={scan}&confidence=High&search=a&sort=domain")
    push = resp.headers.get("HX-Push-Url", "")
    assert push.startswith("/results?")
    assert f"scan_id={scan}" in push
    assert "confidence=High" in push
    assert "search=a" in push
    assert "sort=domain" in push


def test_push_url_roundtrips_to_same_filtered_view(client, db) -> None:
    scan = make_scan(db, "Round")
    seed_result(db, scan, "high.com", confidence_level="High")
    seed_result(db, scan, "low.com", confidence_level="Low")

    resp = client.get(f"/fragments/results?scan_id={scan}&confidence=High")
    pushed = resp.headers["HX-Push-Url"]
    # Following the pushed URL as a full page reproduces the filtered view.
    full = client.get(pushed).text
    assert "high.com" in full and "low.com" not in full


def test_results_page_prefills_filter_state(client, db) -> None:
    scan = make_scan(db, "Prefill")
    seed_result(db, scan, "roof.com", confidence_level="High")
    html = client.get(f"/results?scan_id={scan}&search=roof&confidence=High&sort=domain").text
    # Search box carries the term; the High confidence checkbox is checked;
    # the sort option is selected.
    assert 'value="roof"' in html
    assert 'value="High"' in html and "checked" in html
    assert '<option value="domain" selected' in html
    assert "roof.com" in html


# --- Stop Scan button (final polish) ----------------------------------------


def test_running_scan_shows_stop_button(client, db, launcher) -> None:
    scan = make_scan(db, "StopMe")
    _queue(db, scan, 3)
    # Start it so it is running.
    frag = client.post(f"/fragments/scans/{scan}/start").text
    assert "Running" in frag
    assert "Stop scan" in frag  # Stop shown while running
    assert "Start scan" not in frag  # no duplicate Start


def test_pending_scan_has_no_stop_button(client, db) -> None:
    scan = make_scan(db, "Pend")
    _queue(db, scan, 2)
    html = client.get(f"/scans/{scan}/progress").text
    assert "Start scan" in html
    assert "Stop scan" not in html


def test_stop_action_calls_cancellation_and_shows_cancelled(client, db, launcher) -> None:
    scan = make_scan(db, "CancelMe")
    _queue(db, scan, 3)
    client.post(f"/fragments/scans/{scan}/start")

    frag = client.post(f"/fragments/scans/{scan}/stop").text
    assert launcher.stopped == [scan]  # existing cancellation mechanism used
    assert "Cancelled" in frag
    assert ScanSessionRepository(db).get_by_id(scan).status == "cancelled"


def test_cancelled_scan_does_not_poll(client, db, launcher) -> None:
    scan = make_scan(db, "NoPoll")
    _queue(db, scan, 2)
    client.post(f"/fragments/scans/{scan}/start")
    client.post(f"/fragments/scans/{scan}/stop")

    frag = client.get(f"/fragments/scans/{scan}/progress").text
    assert "every 2s" not in frag  # polling stopped
    assert "Cancelled" in frag


def test_stop_prevents_duplicate_actions(client, db, launcher) -> None:
    """After stopping, neither Start nor Stop is offered, and a repeated stop
    is a safe no-op (no second cancellation call)."""
    scan = make_scan(db, "Dup")
    _queue(db, scan, 2)
    client.post(f"/fragments/scans/{scan}/start")
    client.post(f"/fragments/scans/{scan}/stop")

    frag = client.get(f"/fragments/scans/{scan}/progress").text
    assert "Start scan" not in frag and "Stop scan" not in frag

    # A duplicate stop on an already-cancelled scan does not call stop again.
    client.post(f"/fragments/scans/{scan}/stop")
    assert launcher.stopped == [scan]  # still only one cancellation


def test_stop_unknown_scan_404(client) -> None:
    assert client.post("/fragments/scans/9999/stop").status_code == 404


# --- FR-012 tag filter control (final polish) -------------------------------


def _tag_and_assign(db, website_id, name):
    from src.database.repository import TagRepository

    tag = TagRepository(db).create(name)
    TagRepository(db).assign_to_website(website_id, tag.id)
    return tag.id


def test_results_page_shows_tag_filter_control(client, db) -> None:
    scan = make_scan(db, "TagUI")
    wid = seed_result(db, scan, "shop.com", confidence_level="High")
    tid = _tag_and_assign(db, wid, "Hot Lead")

    html = client.get(f"/results?scan_id={scan}").text
    assert 'name="tag_ids"' in html
    assert "Hot Lead" in html
    assert f'value="{tid}"' in html


def test_no_tag_control_when_no_tags(client, db) -> None:
    scan = make_scan(db, "NoTags")
    seed_result(db, scan, "shop.com")
    html = client.get(f"/results?scan_id={scan}").text
    assert 'name="tag_ids"' not in html  # control hidden when there are no tags


def test_tag_filter_fragment_filters_and_persists(client, db) -> None:
    scan = make_scan(db, "TagFrag")
    a = seed_result(db, scan, "tagged.com", confidence_level="High")
    seed_result(db, scan, "untagged.com", confidence_level="High")
    tid = _tag_and_assign(db, a, "Hot Lead")

    resp = client.get(f"/fragments/results?scan_id={scan}&tag_ids={tid}")
    assert "tagged.com" in resp.text and "untagged.com" not in resp.text
    # Selected tag is reflected in the pushed URL so it survives paging/refresh.
    assert f"tag_ids={tid}" in resp.headers.get("HX-Push-Url", "")


def test_selected_tag_checkbox_checked_on_full_page(client, db) -> None:
    scan = make_scan(db, "TagChecked")
    wid = seed_result(db, scan, "shop.com")
    tid = _tag_and_assign(db, wid, "Hot Lead")

    html = client.get(f"/results?scan_id={scan}&tag_ids={tid}").text
    assert "checked" in html  # the selected tag checkbox is pre-checked


def test_tag_name_with_markup_is_escaped_in_filter(client, db) -> None:
    """XSS safety unchanged: a tag name with markup renders escaped."""
    scan = make_scan(db, "TagXSS")
    wid = seed_result(db, scan, "shop.com")
    _tag_and_assign(db, wid, "<script>alert(1)</script>")

    html = client.get(f"/results?scan_id={scan}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- Export UI + download (FR-013 / FR-020) ---------------------------------


def test_results_page_shows_export_link_with_filter(client, db) -> None:
    scan = make_scan(db, "ExpUI")
    seed_result(db, scan, "shop.com", confidence_level="High")
    html = client.get(f"/results?scan_id={scan}&confidence=High").text
    assert "Export CSV" in html
    # The export link carries the active filter.
    assert "/export?" in html
    assert "confidence=High" in html


def test_no_export_link_when_no_results(client, db) -> None:
    scan = make_scan(db, "ExpEmpty")
    seed_result(db, scan, "x.com", confidence_level="Low")
    frag = client.get(f"/fragments/results?scan_id={scan}&confidence=High").text
    assert "No websites match" in frag
    assert "Export CSV" not in frag


def test_export_download_route_returns_csv(client, db) -> None:
    scan = make_scan(db, "Dl")
    seed_result(db, scan, "shop.com", confidence_level="High", prospect_score=88)

    resp = client.get(f"/export?scan_id={scan}")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    assert "shop.com" in resp.text


def test_export_download_honors_filter(client, db) -> None:
    scan = make_scan(db, "DlF")
    seed_result(db, scan, "high.com", confidence_level="High")
    seed_result(db, scan, "low.com", confidence_level="Low")

    resp = client.get(f"/export?scan_id={scan}&confidence=High")
    assert "high.com" in resp.text and "low.com" not in resp.text


# --- Scan history section (FR-016) ------------------------------------------


def _hist_scan(db, website_id, name, *, prospect=None, classification=None, platforms=()):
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


def test_domain_detail_shows_history_with_changes(client, db) -> None:
    w = WebsiteRepository(db).create(domain="x.com")
    _hist_scan(
        db, w.id, "First scan", prospect=60, classification="Warm", platforms=("Google Ads",)
    )
    _hist_scan(
        db,
        w.id,
        "Second scan",
        prospect=90,
        classification="Hot",
        platforms=("Google Ads", "Meta Pixel"),
    )

    html = client.get(f"/websites/{w.id}").text
    assert "Scan history" in html
    assert "First scan" in html and "Second scan" in html
    assert "Meta Pixel" in html  # added-platform change shown
    assert "Warm" in html and "Hot" in html  # classification change


def test_domain_detail_no_history_message(client, db) -> None:
    w = WebsiteRepository(db).create(domain="fresh.com")
    html = client.get(f"/websites/{w.id}").text
    assert "Scan history" in html
    assert "No previous scans" in html


def test_history_scan_name_is_escaped(client, db) -> None:
    """XSS safety: a scan name containing markup renders escaped."""
    w = WebsiteRepository(db).create(domain="x.com")
    _hist_scan(
        db,
        w.id,
        "<script>alert(1)</script>",
        prospect=60,
        classification="Warm",
        platforms=("Google Ads",),
    )

    html = client.get(f"/websites/{w.id}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- Settings page (FR-017) -------------------------------------------------


def test_settings_page_renders_editable_fields(client) -> None:
    html = client.get("/settings").text
    assert "Settings" in html
    assert 'name="SCANNER_TIMEOUT_SECONDS"' in html
    assert "High confidence threshold" in html


def test_settings_save_persists(client, db) -> None:
    resp = client.post("/settings", data={"SCANNER_TIMEOUT_SECONDS": "45"})
    assert resp.status_code == 200
    assert "Saved" in resp.text
    from src.database.repository import SettingRepository

    assert SettingRepository(db).get("SCANNER_TIMEOUT_SECONDS") == "45"


def test_settings_save_invalid_shows_error(client) -> None:
    resp = client.post("/settings", data={"SCANNER_MAX_CONCURRENT_SCANS": "-3"})
    assert "flash error" in resp.text


def test_settings_page_marks_env_locked_readonly(client, db, tmp_path, monkeypatch) -> None:
    """An env-locked setting is shown but not editable."""
    # Rebuild a client whose config has an env-sourced key.
    from fastapi.testclient import TestClient
    from src.core.config import load_config
    from src.web.app import create_full_app
    from tests.web.conftest import FakeLauncher

    monkeypatch.setenv("SCANNER_TIMEOUT_SECONDS", "42")
    cfg = load_config()  # reads real config.default.yaml + the env var
    app = create_full_app(db=db, config=cfg, scan_launcher=FakeLauncher(db))
    c = TestClient(app)
    html = c.get("/settings").text
    assert "Environment" in html  # source badge
    # The env-locked value is shown as text, not an editable input.
    assert 'name="SCANNER_TIMEOUT_SECONDS"' not in html


def test_setting_value_is_neutralized(client, db) -> None:
    """XSS/robustness: a manually-corrupted setting value never reaches the page.

    Settings are integers from a fixed whitelist, so a non-numeric (or markup)
    value is rejected by validation on write and, defensively, falls back to the
    safe config default on read -- the corrupt string is never rendered.
    """
    from src.database.repository import SettingRepository

    # Plant a malicious value directly (bypassing validation).
    SettingRepository(db).set("SCANNER_TIMEOUT_SECONDS", "<script>alert(1)</script>")
    html = client.get("/settings").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" not in html  # not even escaped -- it never renders
    assert 'value="30"' in html  # fell back to the safe default


# --- Database backup UI (FR-009 AC-006) -------------------------------------


def _backup_web_client(db, tmp_path):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from src.core.config import load_config
    from src.web.app import create_full_app
    from tests.web.conftest import FakeLauncher

    cfg = replace(load_config(), database_backup_dir=str(tmp_path / "backups"))
    return TestClient(create_full_app(db=db, config=cfg, scan_launcher=FakeLauncher(db)))


def test_settings_page_has_backup_action(client) -> None:
    html = client.get("/settings").text
    assert "Database backup" in html
    assert 'action="/settings/backup"' in html


def test_backup_action_creates_and_lists_backup(db, tmp_path) -> None:
    WebsiteRepository(db).create(domain="example.com")
    c = _backup_web_client(db, tmp_path)

    resp = c.post("/settings/backup")
    assert resp.status_code == 200
    assert "Backup created" in resp.text
    # The new backup is now listed on the page.
    assert ".db" in resp.text
    from pathlib import Path

    assert list(Path(tmp_path / "backups").glob("*.db"))


def test_backup_action_invalid_destination_shows_error(db, tmp_path) -> None:
    (tmp_path / "backups").write_text("not a dir")
    c = _backup_web_client(db, tmp_path)
    resp = c.post("/settings/backup")
    assert "flash error" in resp.text
