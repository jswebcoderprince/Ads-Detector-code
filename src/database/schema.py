"""SQLite schema definitions for Ads Detector.

Table structures follow docs/DATABASE_DESIGN.md exactly (Section 7, "Table
Structures"). Foreign keys and indexes follow Sections 8-10 of that document.

Additions beyond the literal column lists in DATABASE_DESIGN.md:
  - ``detections.confidence``. DATABASE_DESIGN.md Section 7 omits this column,
    but docs/DETECTION_ENGINE.md Section 18 lists it, and FR-012
    (filtering by confidence) and FR-008 (confidence scoring) both require a
    per-detection score. The two documents conflict; DETECTION_ENGINE.md is
    treated as authoritative here because it is the document that specifies
    the detection record itself. See migrations.py for the upgrade path
    applied to databases created before this column existed.
  - ``detections.scan_id``. Without it a detection cannot be attributed to a
    particular scan, which makes FR-016 (Scan History -- comparing repeated
    scans of the same domain) impossible and forces a re-scan to *delete*
    prior detections to avoid mixing scans. With it, each scan's detections
    coexist and "scores are not carried over" (docs/CONFIDENCE_SCORING.md) is
    satisfied by reading the current scan's rows rather than by deletion.
    Nullable so pre-existing detection rows remain valid. Migration 002.
  - ``scan_results.error_message`` and ``scan_results.duration_ms``. Required
    by FR-006 ("Database Storage": store status, duration, error_message) so
    a failed scan can show the user *why* it failed. Migration 004.
  - ``scan_artifacts`` table. FR-006 ("Technical Data") requires the raw
    captured signals to be stored, not just the derived detections. Storing
    them lets the Detection Engine be re-run against improved rules without
    re-scanning every domain (the expensive, blockable operation). HTML is
    zlib-compressed and held as a BLOB; all other captured lists are JSON
    text. Migration 003.
  - Phase 3 (migrations 005-006, see migrations.py):
      * ``websites.is_starred`` / ``websites.starred_at`` for the FR-014 star
        / bookmark system.
      * ``scan_results.confidence_level`` / ``scan_results.classification``
        for the FR-008 confidence label and Hot/Warm/Cold prospect
        classification, stored on scan_results (not a separate
        confidence_scores table) per PHASE3_DECISIONS.md D-5.
  - Indexes on foreign key columns (scan_queue.scan_id, scan_queue.website_id,
    scan_results.website_id, scan_results.scan_id, detections.website_id,
    notes.website_id, website_tags.website_id, website_tags.tag_id). SQLite
    does not auto-index foreign keys, and DATABASE_DESIGN.md Section 14
    ("Performance Requirements") requires supporting 100,000+ websites with
    proper indexing -- these are a direct, low-risk consequence of that
    requirement rather than a schema deviation.
  - `PRAGMA foreign_keys = ON` is required at connection time (see
    connection.py) because SQLite does not enforce foreign keys by default.
"""

from __future__ import annotations

# Order matters: tables are created in dependency order so foreign key
# references always point at an already-created table.
SCHEMA_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS scan_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_name TEXT NOT NULL,
        total_domains INTEGER NOT NULL DEFAULT 0,
        completed_domains INTEGER NOT NULL DEFAULT 0,
        failed_domains INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        completed_at DATETIME
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS websites (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        domain TEXT NOT NULL UNIQUE,
        url TEXT,
        is_starred BOOLEAN NOT NULL DEFAULT 0,
        starred_at DATETIME,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS scan_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_id INTEGER NOT NULL,
        website_id INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        started_at DATETIME,
        completed_at DATETIME,
        FOREIGN KEY (scan_id) REFERENCES scan_sessions (id),
        FOREIGN KEY (website_id) REFERENCES websites (id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS scan_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        website_id INTEGER NOT NULL,
        scan_id INTEGER NOT NULL,
        ads_detected BOOLEAN NOT NULL DEFAULT 0,
        confidence_score INTEGER,
        confidence_level TEXT,
        prospect_score INTEGER,
        classification TEXT,
        error_message TEXT,
        duration_ms INTEGER,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (website_id) REFERENCES websites (id),
        FOREIGN KEY (scan_id) REFERENCES scan_sessions (id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS detections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        website_id INTEGER NOT NULL,
        scan_id INTEGER,
        platform TEXT NOT NULL,
        evidence TEXT NOT NULL,
        confidence INTEGER,
        detected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (website_id) REFERENCES websites (id),
        FOREIGN KEY (scan_id) REFERENCES scan_sessions (id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS scan_artifacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_id INTEGER NOT NULL,
        website_id INTEGER NOT NULL,
        final_url TEXT,
        status_code INTEGER,
        load_time_ms INTEGER,
        html BLOB,
        script_urls TEXT,
        inline_scripts TEXT,
        request_urls TEXT,
        cookie_names TEXT,
        response_headers TEXT,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (scan_id) REFERENCES scan_sessions (id),
        FOREIGN KEY (website_id) REFERENCES websites (id),
        UNIQUE (scan_id, website_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        website_id INTEGER NOT NULL,
        note_text TEXT NOT NULL,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME,
        FOREIGN KEY (website_id) REFERENCES websites (id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tag_name TEXT NOT NULL UNIQUE,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS website_tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        website_id INTEGER NOT NULL,
        tag_id INTEGER NOT NULL,
        FOREIGN KEY (website_id) REFERENCES websites (id),
        FOREIGN KEY (tag_id) REFERENCES tags (id),
        UNIQUE (website_id, tag_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS exports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_name TEXT NOT NULL,
        export_type TEXT NOT NULL,
        record_count INTEGER NOT NULL DEFAULT 0,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        type TEXT NOT NULL,
        is_read BOOLEAN NOT NULL DEFAULT 0,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        setting_name TEXT NOT NULL UNIQUE,
        setting_value TEXT,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """,
]

# Indexes per DATABASE_DESIGN.md Section 8, plus FK-support indexes noted
# in the module docstring above.
INDEX_STATEMENTS: list[str] = [
    "CREATE INDEX IF NOT EXISTS idx_websites_domain ON websites (domain);",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_confidence_score "
    "ON scan_results (confidence_score);",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_ads_detected " "ON scan_results (ads_detected);",
    "CREATE INDEX IF NOT EXISTS idx_detections_platform ON detections (platform);",
    # FR-012 allows filtering results by confidence threshold.
    "CREATE INDEX IF NOT EXISTS idx_detections_confidence ON detections (confidence);",
    "CREATE INDEX IF NOT EXISTS idx_tags_tag_name ON tags (tag_name);",
    "CREATE INDEX IF NOT EXISTS idx_scan_queue_scan_id ON scan_queue (scan_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_queue_website_id ON scan_queue (website_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_website_id ON scan_results (website_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_scan_id ON scan_results (scan_id);",
    "CREATE INDEX IF NOT EXISTS idx_detections_website_id ON detections (website_id);",
    # FR-016 (scan history) reads a single scan's detections for a website.
    "CREATE INDEX IF NOT EXISTS idx_detections_website_scan "
    "ON detections (website_id, scan_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_artifacts_scan_id " "ON scan_artifacts (scan_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_artifacts_website_id " "ON scan_artifacts (website_id);",
    # FR-014 star filter; FR-012 combined result filtering.
    "CREATE INDEX IF NOT EXISTS idx_websites_is_starred ON websites (is_starred);",
    "CREATE INDEX IF NOT EXISTS idx_scan_results_filter "
    "ON scan_results (scan_id, ads_detected, confidence_score);",
    "CREATE INDEX IF NOT EXISTS idx_notes_website_id ON notes (website_id);",
    "CREATE INDEX IF NOT EXISTS idx_website_tags_website_id ON website_tags (website_id);",
    "CREATE INDEX IF NOT EXISTS idx_website_tags_tag_id ON website_tags (tag_id);",
]

TABLE_NAMES: tuple[str, ...] = (
    "scan_sessions",
    "websites",
    "scan_queue",
    "scan_results",
    "detections",
    "scan_artifacts",
    "notes",
    "tags",
    "website_tags",
    "exports",
    "notifications",
    "settings",
)
