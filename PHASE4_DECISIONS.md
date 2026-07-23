# Phase 4 — Decision Record

This document defines the scope and technical decisions for **Phase 4: Export &
History**, before any feature code is written. It is the engineering source of
truth for *why* Phase 4 is built the way it is; the requirement documents in the
`Ads_Detector` repository remain the source of truth for *what* is built, and
`PHASE4_PREPARATION_AUDIT.md` is the architecture review this plan follows.

**Branch:** `phase-4-export-history` (cut from `phase3-stable` @ `b42aa6a`).
`phase2-stable` and `phase3-stable` are frozen and must not be modified.

**Status:** plan for review. No feature code until this is approved.

---

## 1. Phase 4 Scope

Per `DEVELOPMENT_ROADMAP.md`, Phase 4 is **Export & History**. This phase turns
the reviewed, organized prospect data from Phase 3 into deliverable output and
adds the ability to compare a domain across repeated scans.

**In scope (four features, staged):**

| FR | Feature |
|---|---|
| FR-013 | Export System — export the *currently filtered* result set |
| FR-020 | Download Results — file delivery of an export |
| FR-016 | Scan History — view/compare a domain across repeated scans |
| FR-017 | Application Settings — user-configurable behavior via the `settings` table |
| FR-009 AC-006 | Database Backup — closes a long-standing Phase 2 gap; small and ops-adjacent |

The audit confirmed **no blocking dependencies**: the `exports` and `settings`
tables already exist, and `detections.scan_id` + `scan_artifacts` (Phase 2)
already make scan history possible. Phase 4 is additive.

---

## 2. Features Included

1. **Export (FR-013 / FR-020)** — the highest-value item. Export the result set
   for the *active filter* (not the whole scan), reusing `ResultQueryService`
   so the export and the on-screen table can never disagree. Deliver as a CSV
   download; record each export in the existing `exports` table.
2. **Scan History (FR-016)** — a per-domain timeline of results across scans
   (detections, confidence, prospect score over time), surfaced on the domain
   detail page.
3. **Settings (FR-017)** — wire the existing `settings` table so a user can
   adjust operational parameters (scan timeout, concurrency, confidence
   thresholds) from the UI, overlaying the file/env configuration.
4. **Backup (FR-009 AC-006)** — a safe, consistent database backup routine.

---

## 3. Features Intentionally Deferred

These are **out of Phase 4** and must not be pulled in (scope-creep risk R-5
from the audit):

| Deferred | Belongs to | Why |
|---|---|---|
| Notifications (FR-018) | Phase 5 | Reliability/alerts, not export/history |
| Security & privacy hardening (FR-019) | Phase 5 | Separate hardening phase |
| Authentication / multi-tenancy | SaaS transition | Product is single-user local |
| CSRF / CSP / rate limiting | Phase 5 / hosted | Not needed for localhost tool |
| PostgreSQL migration | SaaS transition | SQLite is the v1 engine |
| Docker packaging, monitoring | Phase 6 | Deployment phase |
| Distributed scanning | Future | Beyond single-host scope |
| Billing / usage limits | SaaS transition | Not in any FR |
| Bulk actions, note-edit UI, dashboard auto-refresh | Phase 3 carry-overs | Low severity; optional polish, not Phase 4 |

---

## 4. Architecture Decisions

**D4-1 — Export reuses the Phase 3 filtering system.**
The export path builds a `ResultFilter` (the same object the results page uses)
and runs it through `ResultQueryService`, then serializes to CSV. Rationale:
FR-012 AC-004 requires "filtered data can be exported separately," and reusing
the one filter builder guarantees the export equals what the user sees. No
second query path, no duplicated filter logic.

**D4-2 — CSV as the export format (with an injection guard).**
FR-013 specifies CSV. Cells beginning with `= + - @` (and tab/CR) are prefixed
so spreadsheet applications do not execute them as formulas (CSV injection).
Export columns follow FR-015 ("export files should include tags, notes") and
FR-011 (domain, ads, platforms, confidence, prospect score, classification).

**D4-3 — Export is recorded, files are transient.**
Each export writes a row to the existing `exports` table (file_name,
export_type, record_count, created_at) for history. The generated file is
streamed to the client; long-term file storage is not introduced (matches the
"temporary storage before download" note in `EXPORT_ENGINE.md`).

**D4-4 — Scan history is read-only and derives from existing data.**
No new scan behavior. History reads the multiple `scan_results` / `detections`
rows per website that already exist (one set per `scan_id`). The first cut is a
per-domain timeline; rich cross-scan diffing is deferred to keep scope tight
(audit risk R-3).

**D4-5 — Settings overlay configuration; file/env remains the base.**
The `Config` object (YAML → .env → env vars) stays the base layer. Persisted
`settings` rows overlay it at runtime for the specific, user-tunable keys
(timeout, concurrency, thresholds). Precedence, top to bottom:
`environment variable > .env > settings table > config.default.yaml`. This
keeps deployment overrides authoritative while letting a local user tune
behavior from the UI. (**Open decision — see §8.**)

**D4-6 — Backup via SQLite `VACUUM INTO`, not a raw file copy.**
`VACUUM INTO` produces a consistent snapshot even if a scan is mid-write,
avoiding the torn-copy risk of copying the file directly (audit risk R-6).
Backups are written to the already-configured `DATABASE_BACKUP_DIR`.

**D4-7 — Same layered architecture as Phase 3.**
New logic lives in services (`export`, `scan_history`, `settings`, `backup`),
exposed via API routers and HTMX views; templates stay display-only; the
`exports`/`settings` tables get repositories. No business logic in routers or
templates.

---

## 5. Database Impact

**Goal: zero or minimal, additive-only schema change.** The tables Phase 4
needs already exist.

| Table | Change | Notes |
|---|---|---|
| `exports` | wire `ExportRepository` (exists, currently unused) | columns present: file_name, export_type, record_count, created_at |
| `settings` | add `SettingRepository` (no schema change) | key/value/updated_at already present |
| `scan_results`, `detections`, `scan_artifacts` | none | history reads existing per-scan rows |
| `websites` | none | — |

**Possible additive migration (007), only if a real need emerges during build:**
- `exports.scan_id` (attribute an export to a scan) and/or `exports.filter_json`
  (record what filter produced it) — *nice-to-have, decide during Stage A*.
- `scan_queue.retry_count` / `priority` — **not** planned for Phase 4 (FR-005
  deferral); only if History work surfaces a concrete need.

If any migration is required it will be **007** (and 008…), additive and
nullable, following the existing versioned mechanism — never editing a released
migration.

---

## 6. Migration Strategy

Unchanged from the discipline established in Phase 2/3:

- **Versioned, append-only** migrations in `migrations.py`; released migrations
  are never edited or renumbered.
- **Additive and nullable** only — existing Phase-3 databases upgrade in place
  with no data loss.
- **Atomic** — the explicit-`BEGIN` transaction wrap (added Phase 3) guarantees
  a failed migration rolls back completely.
- **Parity** — a fresh database must remain schema-identical to a migrated one.
- **Tested before use** — every migration ships with tests against (a) an empty
  database, (b) the latest Phase-3 database, and (c) rollback safety, exactly as
  migrations 005–006 were.

Default expectation for Phase 4: **no new migration** (features use existing
tables). Any migration that does land clears the full bar above.

---

## 7. Testing Strategy

Per-stage, each stage green before the next; maintain the 331-test baseline at
100% pass and ruff-clean, plus a final live uvicorn smoke run (the practice that
caught real issues in Phases 2–3).

**Export (Stage A)**
- Export honors every filter, including tags (reuses the filter tests' shape).
- Exported row count equals `ResultQueryService.count` for the same filter.
- CSV injection guard: cells starting with `= + - @` are neutralized.
- Notes and tags appear in the export (FR-015 AC-005).
- Download response has correct `Content-Type` / `Content-Disposition`.
- An `exports` history row is written with the right `record_count`.

**Scan History (Stage B)**
- Multiple scans of one domain return an ordered timeline.
- No cross-scan bleed (history scoped to the website).
- Empty history (never re-scanned) renders cleanly.

**Settings (Stage C)**
- Persist and read back a setting.
- Overlay precedence (D4-5) is correct: env > .env > settings > default.
- Invalid setting values are rejected (mirrors config validation).

**Backup (Stage D)**
- `VACUUM INTO` produces a valid, openable database with the same data.
- Backup succeeds while a write is in progress (no torn copy).

**Cross-cutting**
- API envelope, validation errors, and XSS-safety patterns from Phase 3 remain
  green and are extended to the new endpoints.

---

## 8. Open Decisions (need sign-off before Stage A)

1. **Settings precedence (D4-5).** Proposed: `env > .env > settings table >
   config.default.yaml`. Confirm, or prefer the DB to win over env for the
   user-tunable keys.
2. **Export scope default.** Proposed: export the *active filter* set (FR-012
   AC-004). Confirm that a filtered export — not the whole scan — is the
   intended default.
3. **`exports` metadata migration.** Proposed: start with the existing columns
   only (no migration); add `exports.scan_id` / `filter_json` **only if** the
   export-history UI needs them. Confirm, or ask for the richer record upfront.
4. **Scan-history depth.** Proposed: a per-domain timeline now; defer rich
   detection-diff. Confirm this is enough for Phase 4.

---

## Summary

Phase 4 delivers Export (FR-013/020), Scan History (FR-016), Settings (FR-017),
and Backup (FR-009 AC-006) — all additive on top of `phase3-stable`, reusing the
Phase 3 filtering system and the already-provisioned `exports`/`settings`
tables. Notifications, auth, PostgreSQL, and Docker are explicitly deferred to
Phase 5/6 and the SaaS transition. The migration and testing discipline is
unchanged from Phases 2–3. Implementation follows the staged order in
`PHASE4_PREPARATION_AUDIT.md` (Export → History → Settings → Backup) and starts
only after this plan and the four open decisions in §8 are reviewed.
