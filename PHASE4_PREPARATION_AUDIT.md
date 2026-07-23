# Phase 4 Preparation Audit — Architecture Review

**As of:** end of Phase 3 (`v0.3.0-phase3`, commit `b42aa6a`, branch `phase3-stable`)
**Scope:** a read-only architecture review of the system after Phases 1–3, to
prepare for Phase 4. No code was changed to produce this document.

---

## 1. Current System Status

Phases 1–3 are complete and released (`v0.2.0-phase2`, `v0.3.0-phase3`). The
application is a single Python process exposing a JSON API and a server-rendered
HTMX UI over a local SQLite database.

| Layer | State | Notes |
|---|---|---|
| CSV processing (Phase 1) | ✅ Complete | validation, normalization, dedup, queue build |
| Database layer (Phase 1) | ✅ Complete | repository pattern, versioned migrations |
| Scanner engine (Phase 2) | ✅ Complete | Playwright, isolation, retry, blocked detection |
| Detection engine (Phase 2) | ✅ Complete | 8 platforms, rule-based, evidence-backed |
| Confidence scoring (Phase 2) | ✅ Complete | diminishing-returns, configurable bands |
| Prospect scoring (Phase 3) | ⚠️ 3 of 4 components | Website Quality 10% deferred (D-1) |
| Dashboard / results / detail (Phase 3) | ✅ Complete | FR-010, FR-011 |
| Filtering incl. tags (Phase 3) | ✅ Complete | FR-012 |
| Star / notes / tags (Phase 3) | ✅ Complete | FR-014, FR-015 (note-edit is API-only) |
| REST API (Phase 3) | ✅ 15 endpoints | envelope, background scans |
| HTMX frontend (Phase 3) | ✅ 6 pages | no build system |
| **Export (FR-013/020)** | ❌ Not started | `exports` table + `ExportRepository` exist but **unwired** |
| **Scan history (FR-016)** | ❌ Not started | data model ready (`detections.scan_id`, artifacts) |
| **Settings (FR-017)** | ❌ Not started | `settings` table exists but **unused**; config is via YAML/env |
| **Notifications (FR-018)** | ❌ Not started | `notifications` table exists but **no repository** |

**Test suite:** 331 passing, ruff clean. Verified end-to-end against a live
uvicorn server with real Playwright scanning.

---

## 2. Database Schema Review

**12 application tables + `schema_migrations`; 19 indexes; 6 migrations.** Fresh
and migrated databases are schema-identical (test-verified), and migrations are
atomic (explicit `BEGIN`).

**Active, fully-wired tables:** `scan_sessions`, `websites`, `scan_queue`,
`scan_results`, `detections`, `scan_artifacts`, `notes`, `tags`, `website_tags`.

**Present but UNWIRED (dormant tables):**

| Table | Repository | Wired into API/UI? | Gap |
|---|---|---|---|
| `exports` | `ExportRepository` exists | ❌ never called | FR-013 export not implemented |
| `notifications` | none | ❌ | FR-018 notifications not implemented |
| `settings` | none | ❌ | FR-017 settings not implemented; config is YAML/env only |

**Observations**
- The Phase 4/5 data model is **already provisioned** — export/notification/
  settings tables are in place, so those features are additive, not schema-
  breaking. This is a genuine head start.
- `detections.scan_id` (added Phase 2) + `scan_artifacts` mean **scan history
  (FR-016) is unblocked** — historical results already coexist per scan.
- Missing columns that Phase 4/5 will likely want: `scan_queue.retry_count` /
  `priority` (FR-005 listed them; deferred), a session-level `blocked_domains`
  counter, and possibly `websites.root_domain` (FR-009 mentions it).
- No soft-delete or audit columns anywhere — deletes are hard (`WebsiteRepository.delete`, etc.).

---

## 3. API Architecture Review

FastAPI, 15 endpoints, one `create_app` factory, routers per resource,
dependencies from `app.state`, Pydantic request validation, and a uniform
`{status, message, data}` / `{status, message, error_code}` envelope via
exception handlers. `HTMLSafeJSONResponse` escapes `<>&` as XSS defense.

**Strengths**
- Clean separation: routers → services → repositories; no business logic in
  routers (website detail assembly is a shared service).
- Background scans run in a thread launcher (`ScanLauncher` protocol) with
  cooperative cancellation; fully injectable, so tested without a browser.
- Injectable app factory → deterministic API tests (23 TestClient tests).

**Gaps / debt**
- **No pagination cap enforcement on some list endpoints beyond results**
  (results is capped at 200; tag/notes lists are unbounded — fine at current
  scale, a concern at commercial scale).
- **No API versioning** (`/api/...`, not `/api/v1/...`) — worth deciding before
  any external consumer exists.
- **No rate limiting, no request size limits** beyond CSV size.
- **Background jobs are in-memory** (`ThreadScanLauncher` dict) — a process
  restart loses the "running" registry (the scan itself is resumable from the
  DB queue, but the launcher's knowledge of it is not).
- Export/history/settings/notification endpoints **do not exist yet**.

---

## 4. Frontend Architecture Review

Server-rendered Jinja2 + HTMX (vendored locally), 6 pages + fragment routes,
autoescape enforced, filter state persisted to the URL via `HX-Push-Url`.

**Strengths**
- One process, one language, no npm/build toolchain — low operational overhead.
- Templates are display-only; every route reuses services/repositories.
- Progressive enhancement: pages render server-side; HTMX adds interactivity.

**Gaps / debt**
- **No CSRF protection** on state-changing forms (star/notes/tags/start/stop).
  Acceptable for a single-user localhost tool; **mandatory** before any shared/
  hosted deployment.
- **Note editing not surfaced** in the UI (API supports it).
- **No bulk actions** (bulk star/tag/select) — FR-011 lists them.
- **Dashboard does not auto-refresh** (only the progress page polls).
- **Light theme only.**
- The legacy `src/ui/` package is an **empty stub** superseded by `src/web/` —
  dead directory to remove.

---

## 5. Missing Roadmap Items

Per `DEVELOPMENT_ROADMAP.md`, remaining phases:

**Phase 4 — Export & History** (next):
- **FR-013 Export System** — export the *currently filtered* result set.
- **FR-020 Download Results** — file download delivery.
- **FR-016 Scan History** — compare repeated scans of the same domain.
- **FR-017 Application Settings** — user-configurable behavior (timeout, concurrency, thresholds) via the `settings` table + UI.

**Phase 5 — Reliability & Hardening:**
- **FR-018 Notification System** — scan completion/failure alerts.
- **FR-019 Security & Privacy** — input validation hardening, sandboxing review.
- Expanded error handling, edge-case tests, performance baselines.

**Phase 6 — Deployment & Operability:**
- Docker packaging (incl. Playwright browser binaries), logging/monitoring,
  deployment procedures, database backup (**FR-009 AC-006, still missing**).

**Carried-over Phase 3 deferrals (Low severity):** note-edit UI, bulk actions,
dashboard quick-search, status/date filters, dashboard auto-refresh.

---

## 6. Technical Debt

| # | Item | Severity | Notes |
|---|---|---|---|
| TD-1 | **Connection-per-operation** (57 `connect()` sites, no pooling, no WAL) | High (at scale) | Each repo call opens/closes a connection; ~3 writes/domain → ~300k connects on a 100k scan |
| TD-2 | **Dormant tables** (`exports`, `notifications`, `settings`) + unused `ExportRepository` | Low | Provisioned but unwired; resolve as Phase 4/5 lands |
| TD-3 | **Empty stub packages** `src/export/`, `src/ui/` | Low | `ui` superseded by `web`; remove or populate |
| TD-4 | **Prospect Quality 10% deferred** (renormalized) | Low | Documented (D-1); restore when scanner collects SSL/mobile signals |
| TD-5 | **Doc-vs-schema naming drift** (`detection_results`/`confidence_scores` in FR docs vs shipped `detections`/`scan_results`) | Low | Documented decision (D-5); reconcile docs someday |
| TD-6 | **In-memory job registry** in the launcher | Medium | Lost on restart; scan itself resumes from DB, launcher state does not |
| TD-7 | **Hard deletes, no audit trail** | Low | Fine for v1; matters for multi-user/compliance |
| TD-8 | **Background scan errors are logged, not surfaced** | Medium | A thread-level failure isn't shown to the user beyond per-domain results |

---

## 7. Security Concerns

The application is **explicitly a single-user, local tool** (`PROJECT_SCOPE.md`),
so several items below are non-issues *today* but become blockers the moment it
is shared or hosted.

| # | Concern | Current | Before commercial |
|---|---|---|---|
| SEC-1 | **No authentication / authorization** | By design (documented) | **Required** — user accounts, session auth |
| SEC-2 | **No CSRF protection** on state-changing forms | Acceptable on localhost | **Required** for any hosted deployment |
| SEC-3 | **Scanning untrusted sites** with a real browser | Mitigated: isolated context, no-sandbox flag, downloads blocked, timeouts | Review sandboxing/container isolation (FR-019) |
| SEC-4 | **XSS on notes/tags** | Mitigated: Jinja2 autoescape + `HTMLSafeJSONResponse` | Keep; add CSP header |
| SEC-5 | **No rate limiting / resource caps** on API | N/A single-user | Required before exposure |
| SEC-6 | **SQLite file + artifacts unencrypted at rest** | Local disk | Consider encryption for hosted/multi-tenant |
| SEC-7 | **Stored raw HTML from untrusted sites** in `scan_artifacts` | Stored compressed, never re-rendered | Ensure it is never served/rendered as HTML |
| SEC-8 | **No secrets management** (config via YAML/env) | Adequate for local | Vault/secret store for hosted |

**Positive:** parameterized SQL everywhere (injection-safe), allow-listed sort
keys, FK enforcement on, typed exceptions (no raw stack traces to users).

---

## 8. Scalability Concerns

Documented targets: 100,000+ websites, millions of detection records.

| # | Concern | Impact |
|---|---|---|
| SCALE-1 | **SQLite single-writer** | The binding constraint. Concurrent API reads during a scan write can contend; no WAL mode set. Migrate to PostgreSQL for concurrency/scale. |
| SCALE-2 | **Connection-per-operation** (TD-1) | Connection churn dominates at volume; add a connection/session strategy or WAL + reuse. |
| SCALE-3 | **Browser relaunch per batch** | `scan_domains` runs `asyncio.run` per batch (~400 browser launches for 10k domains); context pooling would help. |
| SCALE-4 | **Single-process, single-host scanning** | No distributed workers; throughput bounded by one machine's browser instances. |
| SCALE-5 | **Full-HTML artifact storage** | Compressed, but millions of pages will grow the DB fast; consider retention/archival policy. |
| SCALE-6 | **Dashboard aggregates scan whole tables** | `MAX(id) per website` subqueries are fine now; will need materialization/caching at millions of rows. |
| SCALE-7 | **Unbounded tag/notes list endpoints** | Add pagination before large datasets. |

None block Phase 4 (Export/History) at expected local scale; SCALE-1/2 are the
first to address if the product moves toward hosted/multi-user.

---

## 9. Features Required Before Commercial Release

Beyond feature-completeness, a commercial (hosted, multi-user, paid) release
needs, roughly in order of necessity:

1. **Authentication & multi-tenancy** (SEC-1) — accounts, data isolation per user.
2. **CSRF + CSP + rate limiting** (SEC-2, SEC-5) — basic web hardening.
3. **PostgreSQL migration** (SCALE-1) — concurrency and scale.
4. **Database backup & restore** (FR-009 AC-006) — still unimplemented.
5. **Export** (FR-013/020) — table-stakes for a lead-gen product.
6. **Billing / usage limits** — not in any FR; required for a paid product.
7. **Deployment/ops** (Phase 6) — Docker, monitoring, logging pipeline.
8. **Distributed scanning** (SCALE-3/4) — for meaningful scan volume as a service.
9. **Legal/compliance** — ToS for scanning third-party sites, data retention, GDPR if EU.

Phases 4–6 cover items 4–7; items 1–3, 8, 9 are **beyond the current roadmap**
and represent the local-tool → SaaS transition (the roadmap's "Future" section).

---

## Recommended Phase 4 Priorities

Phase 4 is **Export & History**. Recommended priority order within it:

1. **FR-013/020 Export** *(highest value)* — the lead-gen payoff; the filtering
   system, prospect scores, notes, and tags already produce everything an
   export needs. Reuse `ResultQueryService` so exports honor the active filter.
2. **FR-016 Scan History** — unblocked by existing schema; high analytical value
   ("did this domain add Meta Pixel since last scan?").
3. **FR-017 Settings** — wire the existing `settings` table so users can adjust
   timeout/concurrency/thresholds from the UI (currently YAML/env only).
4. **FR-009 AC-006 Backup** — small, closes a long-standing Phase 2 gap; natural
   fit alongside settings/ops.

**Explicitly NOT Phase 4:** notifications (Phase 5), security hardening/auth
(Phase 5 / SaaS), Docker (Phase 6), PostgreSQL (SaaS transition).

---

## Dependency Map

```
Export (FR-013/020)
  └─ depends on: ResultQueryService (filter) ✅ Phase 3
                 scan_results + detections + tags + notes ✅
                 exports table + ExportRepository ✅ (present, unwired)
  └─ new: export service (query→CSV), download endpoint, export UI action

Scan History (FR-016)
  └─ depends on: detections.scan_id ✅ Phase 2
                 scan_artifacts ✅ Phase 2 (enables re-derivation)
                 multiple scan_results per website ✅
  └─ new: history query service, comparison view, history UI

Settings (FR-017)
  └─ depends on: settings table ✅ (present, unwired)
                 Config object ✅ (currently YAML/env only)
  └─ new: SettingRepository, settings service that overlays config, settings UI
  └─ risk: reconciling DB settings with the frozen Config load order

Backup (FR-009 AC-006)
  └─ depends on: DATABASE_BACKUP_DIR config ✅ (defined, unused)
  └─ new: backup routine (SQLite file copy / VACUUM INTO), UI/CLI trigger

Notifications (FR-018) — Phase 5
  └─ depends on: notifications table ✅ (present, no repository)
                 scan lifecycle hooks (queue runner completion)
```

Everything Phase 4 needs is either already built (Phase 2/3) or already
provisioned in the schema. **No blocking dependencies.**

---

## Risks

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R-1 | **Settings/Config reconciliation** — DB settings vs the frozen YAML/env `Config` load order | Medium | Medium | Decide precedence explicitly (DB overlays file); keep one read path |
| R-2 | **Export of large filtered sets** blocking the request thread | Medium | Medium | Stream/paginate the export; reuse the count query to warn on size |
| R-3 | **Scan history UI complexity** — diffing detections across scans | Medium | Low | Start with a per-domain timeline; defer rich diff |
| R-4 | **SQLite write contention** if a scan runs during export/history reads | Low (now) | Medium | Enable WAL; keep writes short; address in SCALE-1 |
| R-5 | **Scope creep toward SaaS** (auth/Postgres) inside Phase 4 | Medium | High | Hold the line: Phase 4 = Export & History only |
| R-6 | **Backup consistency** while a scan is writing | Low | Medium | Use `VACUUM INTO` / online backup API, not a raw file copy mid-write |

---

## Suggested Implementation Order (Phase 4)

Staged, each stage independently testable and shippable — mirroring the Phase 3
cadence that worked:

**Stage A — Export (FR-013/020)**
1. Export service: `ResultFilter` → rows → CSV (reuse `ResultQueryService`).
2. Wire `ExportRepository` to record export history.
3. API: `POST /api/export` (filtered) + download endpoint; UI: export action on
   the results page showing the row count before generating.
4. Tests: export honors every filter incl. tags; row count matches; download
   headers; XSS-safe CSV (formula-injection guard for `=+-@`).

**Stage B — Scan History (FR-016)**
5. History service: results/detections per website across scans.
6. UI: per-domain history timeline on the detail page.
7. Tests: multi-scan retrieval, ordering, no cross-scan bleed.

**Stage C — Settings (FR-017)**
8. `SettingRepository` + a settings service that overlays `Config` (decide
   precedence — R-1).
9. Settings UI (timeout, concurrency, confidence thresholds).
10. Tests: persistence, overlay precedence, validation.

**Stage D — Backup (FR-009 AC-006)**
11. Backup routine (`VACUUM INTO` to `DATABASE_BACKUP_DIR`) + UI/CLI trigger.
12. Tests: backup produces a valid, openable copy; safe during writes.

**Then:** audit, tag `v0.4.0-phase4`, branch `phase4-stable` — same release
discipline as Phases 2 and 3.

---

## Summary

The system is in strong shape entering Phase 4: Phases 1–3 are complete,
released, and frozen; 331 tests pass; and **the schema is already provisioned
for Phase 4's features**, so Export, History, and Settings are additive with no
blocking dependencies. The principal debts (connection-per-op, SQLite
single-writer) are scale concerns that do not block Phase 4 but are the first
things to address on any path toward a hosted, multi-user product. The clearest
risk is scope creep — auth, PostgreSQL, and Docker belong to Phase 5/6 and the
SaaS transition, not Phase 4.

**Recommended next action:** begin Phase 4 Stage A (Export), reusing the
Phase 3 filtering system, on a new `phase-4-export-history` branch cut from
`phase3-stable`.
