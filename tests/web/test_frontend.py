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
