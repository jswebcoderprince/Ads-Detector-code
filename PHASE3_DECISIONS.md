# Phase 3 — Decision Record

This document records the technical decisions governing Phase 3 (Dashboard &
User Interaction: FR-010, FR-011, FR-012, FR-014, FR-015, plus completion of
the prospect scoring deferred from FR-008). It is the engineering source of
truth for *why* Phase 3 is built the way it is; the requirement documents in
the `Ads_Detector` repository remain the source of truth for *what* is built.

---

## D-1. Website Quality (10% of the prospect score) is deferred

**Decision:** The prospect score is computed from three of the four
components defined in `FR-008_CONFIDENCE_SCORING.md`, renormalized to 100%.
The fourth component — **Website Quality (10%)** — is **deferred to a later
phase** and contributes nothing to the score for now.

**FR-008's prospect-score formula:**

| Component | Weight | Status in Phase 3 |
|---|---:|---|
| Advertising Activity | 40% | Implemented |
| Detection Confidence | 30% | Implemented |
| Marketing Signals | 20% | Implemented |
| **Website Quality** | **10%** | **Deferred** |

**How the score is computed in Phase 3 (renormalized):**

```
prospect_score = (0.40 * advertising_activity
                + 0.30 * detection_confidence
                + 0.20 * marketing_signals) / 0.90
```

Dividing by `0.90` rescales the three implemented components back to a full
0–100 range, so a website that maxes out the three available signals can
still reach 100. Classification bands are unchanged from FR-008:
**Hot 80–100, Warm 50–79, Cold 0–49.**

**Why defer Website Quality:**

- FR-008 defines the Website Quality component in terms of signals — SSL,
  mobile support, website technology — that the Phase 2 Scanner Engine does
  **not currently collect**. `FR-008` itself labels these signals "Future".
- Inventing a value for an uncollected signal would make the score look
  precise while being arbitrary. Renormalizing the measured components is
  honest: every point in the score is backed by a real observation.
- Collecting quality signals means reopening the Scanner Engine, which is
  out of Phase 3's scope (Dashboard & interaction). Scanner hardening is
  scheduled for Phase 5 per `DEVELOPMENT_ROADMAP.md`.

**Consequence / how to reverse:** when quality signals are collected (Phase 5
scanner work), the formula returns to the full four-component form with no
renormalization. Because the weights live in one place (the prospect scoring
module) and are covered by tests, this is a localized change. Any scan scored
under the renormalized formula can be re-scored from stored `scan_artifacts`
without re-scanning, using the Phase 2 artifact-persistence capability (A1).

**Chosen over the alternatives:** (a) a fixed neutral placeholder for the 10%
(rejected: caps the achievable score and fakes precision), and (b) collecting
quality signals now (rejected: reopens Phase 2 scanner scope).

---

## D-2. Frontend: server-rendered FastAPI + Jinja2 + HTMX

A web UI that consumes the internal API (`API_SPECIFICATION.md`,
`TECH_STACK.md`) is delivered as server-rendered Jinja2 templates with HTMX
for partial updates, served by the same FastAPI process that exposes the JSON
API. No separate JavaScript build toolchain. Chosen over a React SPA and a
desktop shell because the platform is a single-user, locally-deployed tool
(`PROJECT_SCOPE.md`, `KNOWN_LIMITATIONS.md §8`), where a one-language,
one-process, no-build stack is the lowest-risk path to a testable UI.

## D-3. Live scan progress: polling

The dashboard polls `GET /api/scans/{id}/progress` on an interval rather than
using SSE or WebSockets. Simplest, resilient to disconnects, trivially
testable; upgradeable to SSE later without changing the data model.

## D-4. Build sequencing: backend + API first, then frontend

Phase 3 is built in stages. Stage A (migrations, prospect scoring, services,
JSON API, background job runner) is completed and fully tested before any
HTMX frontend work begins. See the gate in D-6.

## D-5. Schema shape: extend `scan_results`, do not add `confidence_scores`

`FR-009` and `FR-008` sketch a separate `confidence_scores` table (and use
the table names `detection_results` / `confidence_scores`). The **shipped**
Phase 2 schema instead folds confidence onto `scan_results` and `detections`
(see `schema.py`). Phase 3 continues that shipped design: `prospect_score`,
`classification`, and `confidence_level` are columns on `scan_results`, and
the star flag is a column on `websites`. This is a deliberate, documented
divergence from those two documents' illustrative table layout; it is not a
new inconsistency but a continuation of the Phase 2 decision. The requirement
docs' *intent* (store a per-result confidence level, classification, and
prospect score) is fully satisfied.

## D-6. Gate before frontend work

No HTMX frontend work begins until **all** of the following pass:

- Database migrations (empty DB, latest Phase 2 DB, rollback safety)
- Prospect scoring tests
- Filter query tests
- All API endpoint tests

---

_Last updated at the start of Phase 3, on branch `phase-3-dashboard`
(based on `phase2-stable`)._
