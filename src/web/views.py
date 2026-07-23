"""Server-rendered HTMX frontend routes (Stage B).

Every route reuses the existing services and repositories for all logic and
passes plain data to Jinja2 templates, which only display it (autoescaped).
Interactive updates return HTML *fragments* that HTMX swaps into the page:

  - scan progress polling            -> _progress.html
  - results filter/search/sort/page  -> _results_table.html
  - star toggle                      -> macros.star_button
  - add/remove note                  -> _notes.html
  - add/remove tag                   -> _tags.html

Full-page routes render a complete document; fragment routes render just the
partial being replaced.
"""

from __future__ import annotations

import os
import tempfile
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from src.csv_processor.exceptions import CSVProcessingError
from src.csv_processor.processor import CSVProcessor
from src.csv_processor.session_builder import build_scan_session
from src.database.repository import (
    NoteRepository,
    ScanQueueRepository,
    ScanSessionRepository,
    StarRepository,
    TagRepository,
    WebsiteRepository,
)
from src.services.backup import BackupError, BackupService
from src.services.dashboard import DashboardService
from src.services.export import ExportService
from src.services.result_query import ResultFilter, ResultQueryService
from src.services.scan_history import ScanHistoryService
from src.services.settings import SettingsService, SettingValidationError
from src.services.website_detail import assemble_website_detail

router = APIRouter(tags=["web"])

PLATFORM_CHOICES = [
    "Google Ads",
    "Google Analytics",
    "Meta Pixel",
    "TikTok Pixel",
    "Microsoft Advertising",
    "LinkedIn Insight Tag",
    "Pinterest Tag",
    "Snap Pixel",
]


def _db(request: Request):
    return request.app.state.db


def _config(request: Request):
    return request.app.state.config


def _render(request: Request, template: str, status_code: int = 200, **ctx) -> HTMLResponse:
    templates = request.app.state.templates
    # Starlette's current signature is TemplateResponse(request, name, context).
    return templates.TemplateResponse(request, template, {**ctx}, status_code=status_code)


# --- Dashboard --------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def home() -> RedirectResponse:
    return RedirectResponse(url="/dashboard", status_code=302)


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    service = DashboardService(_db(request))
    data = service.summary()
    active = service.active_scan()
    return _render(
        request,
        "dashboard.html",
        active="dashboard",
        data=data,
        active_scan=active,
    )


# --- CSV upload / scan creation ---------------------------------------------


@router.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request) -> HTMLResponse:
    return _render(request, "upload.html", active="upload")


@router.post("/upload", response_class=HTMLResponse)
async def upload_submit(
    request: Request,
    scan_name: str = Form(...),
    file: UploadFile = File(...),
) -> HTMLResponse:
    db = _db(request)
    config = _config(request)
    contents = await file.read()

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".csv", mode="wb") as tmp:
            tmp.write(contents)
            tmp_path = tmp.name
        processor = CSVProcessor(
            max_file_size_mb=config.csv_max_file_size_mb, max_rows=config.csv_max_rows
        )
        try:
            result = processor.process(tmp_path)
        except CSVProcessingError as exc:
            return _render(
                request, "upload.html", active="upload", error=str(exc), scan_name=scan_name
            )
        build = build_scan_session(db, result, scan_name=scan_name)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

    # On success, go to the scan progress page (scan is created; user starts it).
    return RedirectResponse(url=f"/scans/{build.scan_session_id}/progress", status_code=303)


# --- Scan progress ----------------------------------------------------------


def _progress_context(request: Request, scan_id: int) -> Optional[dict]:
    db = _db(request)
    scan = ScanSessionRepository(db).get_by_id(scan_id)
    if scan is None:
        return None
    counts = ScanQueueRepository(db).count_by_status(scan_id)
    total = sum(counts.values())
    completed = counts.get("completed", 0)
    failed = counts.get("failed", 0)
    blocked = counts.get("blocked", 0)
    pending = counts.get("pending", 0)
    processing = counts.get("processing", 0)
    done = completed + failed + blocked

    # Derive a single display state (FR-005 / FR-010 scan status).
    #   pending   -> not started; user can start it
    #   running   -> a scan is actively processing the queue
    #   cancelled -> the user stopped it
    #   failed    -> it finished but nothing completed (every item failed)
    #   completed -> it finished with at least one success
    is_finished = scan.status in ("completed", "cancelled") or (total > 0 and done >= total)
    if scan.status == "processing":
        state = "running"
    elif scan.status == "cancelled":
        state = "cancelled"
    elif not is_finished:
        state = "pending"
    elif total > 0 and completed == 0 and (failed + blocked) > 0:
        state = "failed"
    else:
        state = "completed"

    return {
        "scan": scan,
        "state": state,
        "total": total,
        "completed": completed,
        "failed": failed,
        "blocked": blocked,
        "remaining": pending + processing,
        "percent": round((done / total) * 100) if total else 0,
        "running": state == "running",
        "startable": state == "pending",
        "finished": state in ("completed", "failed", "cancelled"),
    }


@router.get("/scans/{scan_id}/progress", response_class=HTMLResponse)
def scan_progress_page(request: Request, scan_id: int) -> HTMLResponse:
    ctx = _progress_context(request, scan_id)
    if ctx is None:
        return _render(request, "not_found.html", status_code=404, thing="Scan")
    return _render(request, "scan_progress.html", active="", scan_id=scan_id, **ctx)


@router.get("/fragments/scans/{scan_id}/progress", response_class=HTMLResponse)
def scan_progress_fragment(request: Request, scan_id: int) -> HTMLResponse:
    ctx = _progress_context(request, scan_id)
    if ctx is None:
        return HTMLResponse("", status_code=404)
    return _render(request, "components/_progress.html", scan_id=scan_id, **ctx)


@router.post("/fragments/scans/{scan_id}/start", response_class=HTMLResponse)
def start_scan_fragment(request: Request, scan_id: int) -> HTMLResponse:
    """Start a scan from the progress page, then return the progress fragment.

    Uses the same ``scan_launcher`` on ``app.state`` that the JSON endpoint
    ``POST /api/scans/{id}/start`` uses -- one start mechanism, not two. HTMX
    swaps the returned fragment in, which then begins polling because the
    scan's state is now 'running'.
    """
    ctx = _progress_context(request, scan_id)
    if ctx is None:
        return HTMLResponse("", status_code=404)
    if ctx["startable"]:
        request.app.state.scan_launcher.start(scan_id)
        ctx = _progress_context(request, scan_id)  # refresh: now running
    return _render(request, "components/_progress.html", scan_id=scan_id, **ctx)


@router.post("/fragments/scans/{scan_id}/stop", response_class=HTMLResponse)
def stop_scan_fragment(request: Request, scan_id: int) -> HTMLResponse:
    """Stop a running scan, then return the progress fragment.

    Uses the same ``scan_launcher`` on ``app.state`` that the JSON endpoint
    ``POST /api/scans/{id}/stop`` uses. Only acts while the scan is running,
    so a repeated/duplicate stop (or a stop on a non-running scan) is a safe
    no-op that just re-renders the current state. The returned fragment shows
    the cancelled state and, because it is no longer running, stops polling.
    """
    ctx = _progress_context(request, scan_id)
    if ctx is None:
        return HTMLResponse("", status_code=404)
    if ctx["running"]:
        request.app.state.scan_launcher.stop(scan_id)
        ctx = _progress_context(request, scan_id)  # refresh: now cancelled
    return _render(request, "components/_progress.html", scan_id=scan_id, **ctx)


# --- Results table ----------------------------------------------------------


def _build_filter(
    scan_id: int,
    search: Optional[str],
    sort: Optional[str],
    page: int,
    ads_detected: Optional[str],
    starred: Optional[str],
    confidence: list[str],
    platforms: list[str],
    tag_ids: list[int],
    min_score: Optional[int],
    max_score: Optional[int],
) -> ResultFilter:
    return ResultFilter(
        scan_id=scan_id,
        search=search or None,
        ads_detected=True if ads_detected == "on" else None,
        starred=True if starred == "on" else None,
        confidence_levels=[c for c in confidence if c],
        platforms=[p for p in platforms if p],
        tag_ids=[t for t in tag_ids if t],
        min_prospect_score=min_score,
        max_prospect_score=max_score,
        sort=sort or None,
        page=page,
        page_size=25,
    )


def _results_context(request: Request, result_filter: ResultFilter) -> dict:
    page = ResultQueryService(_db(request)).query(result_filter)
    # export_qs lets the "Export CSV" link carry the *current* filter. Because
    # the results table fragment re-renders on every filter/pagination change,
    # the link's target updates with it (no JavaScript needed).
    return {
        "page_data": page,
        "filter": result_filter,
        "export_qs": _results_querystring(result_filter),
    }


def _results_querystring(f: ResultFilter) -> str:
    """Canonical /results query string for a filter, for browser-URL persistence.

    Mirrors exactly the query params ``results_page`` reads, so a URL pushed
    after an HTMX swap re-renders the same filtered/paginated view on refresh,
    share, or browser back/forward.
    """
    params: list[tuple[str, str]] = [("scan_id", str(f.scan_id))]
    if f.search:
        params.append(("search", f.search))
    if f.sort:
        params.append(("sort", f.sort))
    if f.page and f.page > 1:
        params.append(("page", str(f.page)))
    if f.ads_detected:
        params.append(("ads_detected", "on"))
    if f.starred:
        params.append(("starred", "on"))
    for level in f.confidence_levels:
        params.append(("confidence", level))
    for platform in f.platforms:
        params.append(("platforms", platform))
    for tag_id in f.tag_ids:
        params.append(("tag_ids", str(tag_id)))
    if f.min_prospect_score is not None:
        params.append(("min_score", str(f.min_prospect_score)))
    if f.max_prospect_score is not None:
        params.append(("max_score", str(f.max_prospect_score)))
    return urlencode(params)


@router.get("/results", response_class=HTMLResponse)
def results_page(
    request: Request,
    scan_id: int = Query(...),
    search: Optional[str] = Query(None),
    sort: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    ads_detected: Optional[str] = Query(None),
    starred: Optional[str] = Query(None),
    confidence: list[str] = Query(default_factory=list),
    platforms: list[str] = Query(default_factory=list),
    tag_ids: list[int] = Query(default_factory=list),
    min_score: Optional[int] = Query(None, ge=0, le=100),
    max_score: Optional[int] = Query(None, ge=0, le=100),
) -> HTMLResponse:
    db = _db(request)
    scan = ScanSessionRepository(db).get_by_id(scan_id)
    if scan is None:
        return _render(request, "not_found.html", status_code=404, thing="Scan")
    result_filter = _build_filter(
        scan_id,
        search,
        sort,
        page,
        ads_detected,
        starred,
        confidence,
        platforms,
        tag_ids,
        min_score,
        max_score,
    )
    ctx = _results_context(request, result_filter)
    return _render(
        request,
        "results.html",
        active="results",
        scan=scan,
        scan_id=scan_id,
        platform_choices=PLATFORM_CHOICES,
        tag_choices=TagRepository(db).list_all(),
        **ctx,
    )


@router.get("/fragments/results", response_class=HTMLResponse)
def results_fragment(
    request: Request,
    scan_id: int = Query(...),
    search: Optional[str] = Query(None),
    sort: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    ads_detected: Optional[str] = Query(None),
    starred: Optional[str] = Query(None),
    confidence: list[str] = Query(default_factory=list),
    platforms: list[str] = Query(default_factory=list),
    tag_ids: list[int] = Query(default_factory=list),
    min_score: Optional[int] = Query(None, ge=0, le=100),
    max_score: Optional[int] = Query(None, ge=0, le=100),
) -> HTMLResponse:
    result_filter = _build_filter(
        scan_id,
        search,
        sort,
        page,
        ads_detected,
        starred,
        confidence,
        platforms,
        tag_ids,
        min_score,
        max_score,
    )
    ctx = _results_context(request, result_filter)
    response = _render(request, "components/_results_table.html", scan_id=scan_id, **ctx)
    # Reflect the active filter + page in the browser URL so a refresh, share,
    # or back/forward restores the same view (filter persistence).
    response.headers["HX-Push-Url"] = "/results?" + _results_querystring(result_filter)
    return response


@router.get("/export")
def export_download(
    request: Request,
    scan_id: int = Query(...),
    search: Optional[str] = Query(None),
    sort: Optional[str] = Query(None),
    ads_detected: Optional[str] = Query(None),
    starred: Optional[str] = Query(None),
    confidence: list[str] = Query(default_factory=list),
    platforms: list[str] = Query(default_factory=list),
    tag_ids: list[int] = Query(default_factory=list),
    min_score: Optional[int] = Query(None, ge=0, le=100),
    max_score: Optional[int] = Query(None, ge=0, le=100),
) -> Response:
    """Download the current filtered results as CSV (FR-013/020).

    A plain link target (not HTMX), so the browser performs a normal download.
    Reuses the same filter builder and export service as the API endpoint;
    ``page``/``page_size`` are irrelevant here (export returns all matches).
    """
    result_filter = _build_filter(
        scan_id,
        search,
        sort,
        1,
        ads_detected,
        starred,
        confidence,
        platforms,
        tag_ids,
        min_score,
        max_score,
    )
    config = _config(request)
    result = ExportService(_db(request), max_rows=config.export_max_rows).export_csv(result_filter)
    return Response(
        content=result.csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{result.filename}"'},
    )


# --- Domain detail ----------------------------------------------------------


# --- Settings (FR-017) ------------------------------------------------------


def _render_settings(
    request: Request, error: Optional[str] = None, message: Optional[str] = None
) -> HTMLResponse:
    db = _db(request)
    config = _config(request)
    return _render(
        request,
        "settings.html",
        active="settings",
        settings=SettingsService(db).list_settings(config),
        backups=BackupService(db.database_path, config.database_backup_dir).list_backups(),
        error=error,
        message=message,
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    return _render_settings(request)


@router.post("/settings/backup", response_class=HTMLResponse)
def settings_backup(request: Request) -> HTMLResponse:
    """Create a database backup, then re-render the settings page with a result."""
    config = _config(request)
    service = BackupService(_db(request).database_path, config.database_backup_dir)
    try:
        result = service.create_backup()
    except BackupError as exc:
        return _render_settings(request, error=str(exc))
    return _render_settings(
        request, message=f"Backup created: {result.file_name} ({result.size_bytes} bytes)."
    )


@router.post("/settings", response_class=HTMLResponse)
async def settings_save(request: Request) -> HTMLResponse:
    """Save changed settings from the form; re-render with a result message.

    Only editable (non env-locked) fields are submitted. Each is validated by
    the settings service; the first validation error is surfaced to the user.
    """
    db = _db(request)
    config = _config(request)
    service = SettingsService(db)
    form = await request.form()

    error = None
    saved = 0
    for spec in service.list_settings(config):
        if not spec["editable"]:
            continue
        raw = form.get(spec["key"])
        if raw is None or raw == "":
            continue
        if str(raw) == str(spec["value"]):
            continue  # unchanged
        try:
            service.set(config, spec["key"], raw)
            saved += 1
        except SettingValidationError as exc:
            error = str(exc)
            break

    message = None if error else (f"Saved {saved} setting(s)." if saved else None)
    return _render_settings(request, error=error, message=message)


@router.get("/websites/{website_id}", response_class=HTMLResponse)
def website_detail_page(request: Request, website_id: int) -> HTMLResponse:
    db = _db(request)
    detail = assemble_website_detail(db, website_id)
    if detail is None:
        return _render(request, "not_found.html", status_code=404, thing="Website")
    history = ScanHistoryService(db).timeline(website_id)
    return _render(request, "domain_detail.html", active="", detail=detail, history=history)


# --- Star toggle fragment ---------------------------------------------------


@router.post("/fragments/websites/{website_id}/star", response_class=HTMLResponse)
def toggle_star(request: Request, website_id: int) -> HTMLResponse:
    db = _db(request)
    stars = StarRepository(db)
    website = WebsiteRepository(db).get_by_id(website_id)
    if website is None:
        return HTMLResponse("", status_code=404)
    website = stars.unstar(website_id) if website.is_starred else stars.star(website_id)
    return _render(request, "components/_star.html", website=website)


# --- Notes fragments --------------------------------------------------------


def _notes_response(request: Request, website_id: int) -> HTMLResponse:
    notes = NoteRepository(_db(request)).list_by_website(website_id)
    return _render(request, "components/_notes.html", notes=notes, website_id=website_id)


@router.post("/fragments/websites/{website_id}/notes", response_class=HTMLResponse)
def add_note(request: Request, website_id: int, note_text: str = Form(...)) -> HTMLResponse:
    text = note_text.strip()
    if text:
        NoteRepository(_db(request)).create(website_id=website_id, note_text=text)
    return _notes_response(request, website_id)


@router.post("/fragments/websites/{website_id}/notes/{note_id}/delete", response_class=HTMLResponse)
def delete_note(request: Request, website_id: int, note_id: int) -> HTMLResponse:
    NoteRepository(_db(request)).delete(note_id)
    return _notes_response(request, website_id)


# --- Tags fragments ---------------------------------------------------------


def _tags_response(request: Request, website_id: int) -> HTMLResponse:
    tags = TagRepository(_db(request)).list_for_website(website_id)
    return _render(request, "components/_tags.html", tags=tags, website_id=website_id)


@router.post("/fragments/websites/{website_id}/tags", response_class=HTMLResponse)
def add_tag(request: Request, website_id: int, tag_name: str = Form(...)) -> HTMLResponse:
    name = tag_name.strip()
    if name:
        repo = TagRepository(_db(request))
        tag = repo.get_or_create(name)
        repo.assign_to_website(website_id, tag.id)
    return _tags_response(request, website_id)


@router.post("/fragments/websites/{website_id}/tags/{tag_id}/remove", response_class=HTMLResponse)
def remove_tag(request: Request, website_id: int, tag_id: int) -> HTMLResponse:
    TagRepository(_db(request)).remove_from_website(website_id, tag_id)
    return _tags_response(request, website_id)
