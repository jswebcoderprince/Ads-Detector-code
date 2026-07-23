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


# --- Dashboard quick search (FR-010) ----------------------------------------


def test_dashboard_shows_search_control(client) -> None:
    html = client.get("/dashboard").text
    assert "Quick search" in html
    assert "/fragments/dashboard/search" in html


def test_dashboard_search_matches_domain(client, db) -> None:
    scan = make_scan(db, "Search")
    seed_result(db, scan, "roofing-pros.com")
    seed_result(db, scan, "plumbing.com")

    frag = client.get("/fragments/dashboard/search?q=roof").text
    assert "roofing-pros.com" in frag
    assert "plumbing.com" not in frag
    assert 'href="/websites/' in frag  # links through to detail


def test_dashboard_search_no_result(client, db) -> None:
    scan = make_scan(db, "Search")
    seed_result(db, scan, "example.com")
    frag = client.get("/fragments/dashboard/search?q=zzz").text
    assert "No websites match" in frag


def test_dashboard_search_empty_query_is_blank(client, db) -> None:
    scan = make_scan(db, "Search")
    seed_result(db, scan, "example.com")
    frag = client.get("/fragments/dashboard/search?q=").text
    assert "example.com" not in frag
    assert "No websites match" not in frag


def test_dashboard_search_term_is_escaped(client, db) -> None:
    scan = make_scan(db, "Search")
    seed_result(db, scan, "example.com")
    frag = client.get("/fragments/dashboard/search?q=<script>x</script>").text
    assert "<script>x</script>" not in frag
    assert "&lt;script&gt;" in frag


# --- Dashboard auto-refresh -------------------------------------------------


def _set_status(db, scan_id, status):
    ScanSessionRepository(db).update_status(scan_id, status=status)


def test_dashboard_polls_while_scan_active(client, db) -> None:
    scan = make_scan(db, "Running")
    _set_status(db, scan, "processing")
    html = client.get("/dashboard").text
    # Live region carries the polling trigger while a scan is processing.
    assert 'hx-get="/fragments/dashboard/live"' in html
    assert 'hx-trigger="every 3s"' in html


def test_dashboard_no_poll_when_idle(client, db) -> None:
    scan = make_scan(db, "Done")
    _set_status(db, scan, "completed")
    html = client.get("/dashboard").text
    assert 'hx-trigger="every 3s"' not in html


def test_dashboard_live_fragment_stops_when_scan_finishes(client, db) -> None:
    scan = make_scan(db, "Transition")
    _set_status(db, scan, "processing")
    active = client.get("/fragments/dashboard/live").text
    assert 'hx-trigger="every 3s"' in active

    _set_status(db, scan, "completed")
    idle = client.get("/fragments/dashboard/live").text
    assert 'hx-trigger="every 3s"' not in idle


# --- Security headers (Phase 5, Track B) ------------------------------------


def test_web_pages_have_security_headers(client) -> None:
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    for header in (
        "content-security-policy",
        "x-frame-options",
        "x-content-type-options",
        "referrer-policy",
        "permissions-policy",
    ):
        assert header in resp.headers, f"missing {header}"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_static_assets_have_security_headers(client) -> None:
    resp = client.get("/static/js/htmx.min.js")
    assert resp.status_code == 200
    assert "content-security-policy" in resp.headers


def test_html_fragment_has_security_headers(client, db) -> None:
    resp = client.get("/fragments/notifications/badge")
    assert resp.status_code == 200
    assert resp.headers["x-frame-options"] == "DENY"


# --- Notifications (Phase 5, Track A) ---------------------------------------


def _seed_notification(db, title="Scan completed", message="'Camp' done.", type="success"):
    from src.services.notifications import NotificationService

    svc = NotificationService(db)
    if type == "error":
        return svc.notify_scan_failed(title, failed=1, total=1)
    return svc.notify_scan_completed("Camp", completed=1, failed=0, total=1)


def test_base_layout_has_notification_bell(client) -> None:
    html = client.get("/dashboard").text
    assert "notif-bell" in html
    assert "/fragments/notifications/badge" in html
    assert 'id="notif-panel"' in html


def test_notification_badge_shows_unread_count(client, db) -> None:
    _seed_notification(db)
    _seed_notification(db)
    frag = client.get("/fragments/notifications/badge").text
    assert "2" in frag
    assert "notif-badge" in frag


def test_notification_badge_empty_when_none_unread(client) -> None:
    frag = client.get("/fragments/notifications/badge").text
    assert "notif-badge" not in frag  # nothing rendered when zero unread


def test_notification_panel_lists_items(client, db) -> None:
    _seed_notification(db)
    frag = client.get("/fragments/notifications").text
    assert "Scan completed" in frag
    assert "Notifications" in frag


def test_notification_panel_empty_state(client) -> None:
    frag = client.get("/fragments/notifications").text
    assert "No notifications yet" in frag


def test_mark_read_fragment_updates_unread(client, db) -> None:
    n = _seed_notification(db)
    resp = client.post(f"/fragments/notifications/{n.id}/read")
    assert resp.status_code == 200
    assert "0 unread" in resp.text
    # badge now empty
    assert "notif-badge" not in client.get("/fragments/notifications/badge").text


def test_delete_notification_fragment(client, db) -> None:
    n = _seed_notification(db)
    resp = client.post(f"/fragments/notifications/{n.id}/delete")
    assert resp.status_code == 200
    assert "No notifications yet" in resp.text


def test_notification_message_is_escaped(client, db) -> None:
    from src.services.notifications import NotificationService

    NotificationService(db).notify_scan_completed(
        "<script>alert(1)</script>", completed=1, failed=0, total=1
    )
    frag = client.get("/fragments/notifications").text
    assert "<script>alert(1)</script>" not in frag
    assert "&lt;script&gt;" in frag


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


# --- Status & date filters (FR-012) -----------------------------------------


def _fail_result(db, website_id, message="timeout"):
    with db.connect() as conn:
        conn.execute(
            "UPDATE scan_results SET error_message = ? WHERE website_id = ?", (message, website_id)
        )
        conn.commit()


def _backdate_result(db, website_id, created_at):
    with db.connect() as conn:
        conn.execute(
            "UPDATE scan_results SET created_at = ? WHERE website_id = ?", (created_at, website_id)
        )
        conn.commit()


def test_results_page_shows_status_and_date_controls(client, db) -> None:
    scan = make_scan(db, "Controls")
    seed_result(db, scan, "a.com")
    html = client.get(f"/results?scan_id={scan}").text
    assert 'name="status"' in html
    assert 'value="completed"' in html and 'value="failed"' in html
    assert 'name="date_range"' in html


def test_status_filter_fragment(client, db) -> None:
    scan = make_scan(db, "Status")
    seed_result(db, scan, "ok.com")
    bad = seed_result(db, scan, "bad.com")
    _fail_result(db, bad)

    frag = client.get(f"/fragments/results?scan_id={scan}&status=failed").text
    assert "bad.com" in frag and "ok.com" not in frag


def test_date_filter_fragment(client, db) -> None:
    scan = make_scan(db, "Dates")
    old = seed_result(db, scan, "old.com")
    seed_result(db, scan, "new.com")
    _backdate_result(db, old, "2020-01-01 00:00:00")

    frag = client.get(
        f"/fragments/results?scan_id={scan}&date_range=custom&date_from=2021-01-01"
    ).text
    assert "new.com" in frag and "old.com" not in frag


def test_status_and_date_filters_combine_and_persist(client, db) -> None:
    scan = make_scan(db, "Combined")
    old = seed_result(db, scan, "old.com")
    seed_result(db, scan, "new.com")
    bad = seed_result(db, scan, "bad.com")
    _backdate_result(db, old, "2020-01-01 00:00:00")
    _fail_result(db, bad)

    resp = client.get(
        f"/fragments/results?scan_id={scan}&status=completed"
        "&date_range=custom&date_from=2021-01-01"
    )
    assert "new.com" in resp.text
    assert "old.com" not in resp.text and "bad.com" not in resp.text
    # Filter persists into the pushed URL.
    pushed = resp.headers["HX-Push-Url"]
    assert "status=completed" in pushed
    assert "date_range=custom" in pushed and "date_from=2021-01-01" in pushed


# --- Bulk selection actions (FR-011 / FR-014) -------------------------------


def test_results_table_has_selection_checkboxes_and_bulk_bar(client, db) -> None:
    scan = make_scan(db, "Bulk")
    seed_result(db, scan, "a.com")
    frag = client.get(f"/fragments/results?scan_id={scan}").text
    assert 'name="website_ids"' in frag
    assert "/fragments/results/bulk-star" in frag
    assert "/fragments/results/bulk-tag" in frag


def test_bulk_star_selected_rows(client, db) -> None:
    scan = make_scan(db, "BulkStar")
    a = seed_result(db, scan, "a.com")
    b = seed_result(db, scan, "b.com")
    c = seed_result(db, scan, "c.com")

    resp = client.post(
        "/fragments/results/bulk-star",
        data={"scan_id": scan, "website_ids": [a, b]},
    )
    assert resp.status_code == 200
    stars = StarRepository(db)
    assert stars.is_starred(a) is True
    assert stars.is_starred(b) is True
    assert stars.is_starred(c) is False


def test_bulk_tag_selected_rows(client, db) -> None:
    scan = make_scan(db, "BulkTag")
    a = seed_result(db, scan, "a.com")
    b = seed_result(db, scan, "b.com")
    seed_result(db, scan, "c.com")

    resp = client.post(
        "/fragments/results/bulk-tag",
        data={"scan_id": scan, "website_ids": [a, b], "bulk_tag": "Hot Lead"},
    )
    assert resp.status_code == 200
    tags = TagRepository(db)
    assert "Hot Lead" in {t.tag_name for t in tags.list_for_website(a)}
    assert "Hot Lead" in {t.tag_name for t in tags.list_for_website(b)}


def test_bulk_action_empty_selection_is_noop(client, db) -> None:
    scan = make_scan(db, "BulkEmpty")
    a = seed_result(db, scan, "a.com")
    resp = client.post("/fragments/results/bulk-star", data={"scan_id": scan})
    assert resp.status_code == 200
    assert StarRepository(db).is_starred(a) is False


def test_bulk_tag_preserves_active_filter(client, db) -> None:
    scan = make_scan(db, "BulkFilter")
    a = seed_result(db, scan, "high.com", confidence_level="High")
    seed_result(db, scan, "low.com", confidence_level="Low")

    resp = client.post(
        "/fragments/results/bulk-tag",
        data={
            "scan_id": scan,
            "website_ids": [a],
            "bulk_tag": "Lead",
            "confidence": "High",
        },
    )
    # Refreshed table honors the confidence filter that was active.
    assert "high.com" in resp.text and "low.com" not in resp.text


def test_bulk_tag_name_is_escaped(client, db) -> None:
    scan = make_scan(db, "BulkXSS")
    a = seed_result(db, scan, "a.com")
    client.post(
        "/fragments/results/bulk-tag",
        data={"scan_id": scan, "website_ids": [a], "bulk_tag": "<script>alert(1)</script>"},
    )
    # The tag now appears as a filter control on the results page; must be escaped.
    html = client.get(f"/results?scan_id={scan}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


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


def test_edit_note_shows_inline_form(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")
    client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "First"})
    note_id = NoteRepository(db).list_by_website(wid)[0].id

    form = client.get(f"/fragments/websites/{wid}/notes/{note_id}/edit").text
    # The edit form posts back to the update endpoint and prefills the text.
    assert f"/fragments/websites/{wid}/notes/{note_id}" in form
    assert "First" in form
    assert "Save" in form and "Cancel" in form


def test_update_note_persists(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")
    client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "Before"})
    note_id = NoteRepository(db).list_by_website(wid)[0].id

    resp = client.post(f"/fragments/websites/{wid}/notes/{note_id}", data={"note_text": "After"})
    assert resp.status_code == 200
    assert "After" in resp.text and "Before" not in resp.text
    assert NoteRepository(db).get_by_id(note_id).note_text == "After"


def test_update_note_empty_keeps_edit_form(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")
    client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "Keep me"})
    note_id = NoteRepository(db).list_by_website(wid)[0].id

    resp = client.post(f"/fragments/websites/{wid}/notes/{note_id}", data={"note_text": "   "})
    # Empty text is rejected: original preserved, edit form still open.
    assert NoteRepository(db).get_by_id(note_id).note_text == "Keep me"
    assert "Save" in resp.text and "Cancel" in resp.text


def test_update_note_markup_is_escaped(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")
    client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "orig"})
    note_id = NoteRepository(db).list_by_website(wid)[0].id

    resp = client.post(
        f"/fragments/websites/{wid}/notes/{note_id}",
        data={"note_text": "<script>alert(1)</script>"},
    )
    assert "<script>alert(1)</script>" not in resp.text
    assert "&lt;script&gt;" in resp.text


def test_cancel_edit_returns_note_list(client, db) -> None:
    scan = make_scan(db)
    wid = seed_result(db, scan, "note.com")
    client.post(f"/fragments/websites/{wid}/notes", data={"note_text": "Stable"})

    listing = client.get(f"/fragments/websites/{wid}/notes").text
    assert "Stable" in listing
    assert "Edit" in listing  # back to the read view, not the edit form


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
