"""Dashboard aggregation service (FR-010).

Produces the summary statistics the dashboard displays: headline cards,
per-platform detection counts, confidence distribution, prospect
classification breakdown, and recent scan history.

Counting model
--------------
A website can be scanned in more than one scan, producing more than one
``scan_results`` row. To avoid inflating headline figures by re-scans, the
distribution and card counts are computed over **distinct websites**, using
each website's most recent result (`MAX(scan_results.id)` per website). This
keeps "Total Websites Scanned" and the Hot/Warm/Cold breakdown reflecting
the current state of each domain rather than its full scan history.

All aggregation is done in SQL rather than by loading rows into Python, per
FR-010's "avoid unnecessary database queries / use optimized calculations".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from src.database.connection import Database
from src.database.models import ScanSession
from src.utils.logger import get_logger

logger = get_logger("services")

# Common table expression: the latest scan_result per website. Reused by the
# card and distribution queries so they all agree on "one row per website".
_LATEST_PER_WEBSITE = """
    latest AS (
        SELECT sr.* FROM scan_results sr
        JOIN (
            SELECT website_id, MAX(id) AS max_id
            FROM scan_results GROUP BY website_id
        ) m ON m.max_id = sr.id
    )
"""


@dataclass
class DashboardData:
    """Everything the dashboard needs, computed in one service call."""

    total_websites_scanned: int
    total_ads_detected: int
    hot_prospects: int
    starred_count: int
    detection_stats: list[tuple[str, int]] = field(default_factory=list)
    confidence_distribution: dict[str, int] = field(default_factory=dict)
    prospect_breakdown: dict[str, int] = field(default_factory=dict)
    recent_scans: list[ScanSession] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_websites_scanned": self.total_websites_scanned,
            "total_ads_detected": self.total_ads_detected,
            "hot_prospects": self.hot_prospects,
            "starred_count": self.starred_count,
            "detection_stats": [{"platform": p, "websites": n} for p, n in self.detection_stats],
            "confidence_distribution": self.confidence_distribution,
            "prospect_breakdown": self.prospect_breakdown,
            "recent_scans": [s.to_dict() for s in self.recent_scans],
        }


class DashboardService:
    """Computes dashboard statistics from the database."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def summary(self, recent_limit: int = 5) -> DashboardData:
        with self._db.connect() as conn:
            cards = self._cards(conn)
            return DashboardData(
                total_websites_scanned=cards["total_websites"],
                total_ads_detected=cards["total_ads"],
                hot_prospects=cards["hot"],
                starred_count=cards["starred"],
                detection_stats=self._detection_stats(conn),
                confidence_distribution=self._confidence_distribution(conn),
                prospect_breakdown=self._prospect_breakdown(conn),
                recent_scans=self._recent_scans(conn, recent_limit),
            )

    def _cards(self, conn: Any) -> dict[str, int]:
        row = conn.execute(f"""
            WITH {_LATEST_PER_WEBSITE}
            SELECT
                (SELECT COUNT(*) FROM latest) AS total_websites,
                (SELECT COUNT(*) FROM latest WHERE ads_detected = 1) AS total_ads,
                (SELECT COUNT(*) FROM latest WHERE classification = 'Hot') AS hot,
                (SELECT COUNT(*) FROM websites WHERE is_starred = 1) AS starred
            """).fetchone()
        return {
            "total_websites": int(row["total_websites"]),
            "total_ads": int(row["total_ads"]),
            "hot": int(row["hot"]),
            "starred": int(row["starred"]),
        }

    def _detection_stats(self, conn: Any) -> list[tuple[str, int]]:
        """Websites-per-platform, most common first (FR-010 §4).

        Counts distinct websites per platform across all detections, so a
        platform detected on many pages of one site still counts once.
        """
        rows = conn.execute(
            "SELECT platform, COUNT(DISTINCT website_id) AS n "
            "FROM detections GROUP BY platform ORDER BY n DESC, platform"
        ).fetchall()
        return [(row["platform"], int(row["n"])) for row in rows]

    def _confidence_distribution(self, conn: Any) -> dict[str, int]:
        """High / Medium / Low counts over the latest result per website."""
        rows = conn.execute(f"""
            WITH {_LATEST_PER_WEBSITE}
            SELECT confidence_level AS label, COUNT(*) AS n
            FROM latest WHERE confidence_level IS NOT NULL
            GROUP BY confidence_level
            """).fetchall()
        counts = {row["label"]: int(row["n"]) for row in rows}
        return {level: counts.get(level, 0) for level in ("High", "Medium", "Low")}

    def _prospect_breakdown(self, conn: Any) -> dict[str, int]:
        """Hot / Warm / Cold counts over the latest result per website."""
        rows = conn.execute(f"""
            WITH {_LATEST_PER_WEBSITE}
            SELECT classification AS label, COUNT(*) AS n
            FROM latest WHERE classification IS NOT NULL
            GROUP BY classification
            """).fetchall()
        counts = {row["label"]: int(row["n"]) for row in rows}
        return {cls: counts.get(cls, 0) for cls in ("Hot", "Warm", "Cold")}

    def _recent_scans(self, conn: Any, limit: int) -> list[ScanSession]:
        rows = conn.execute(
            "SELECT * FROM scan_sessions ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [ScanSession.from_row(row) for row in rows]

    def active_scan(self) -> Optional[ScanSession]:
        """The scan currently processing, if any (FR-010 §2 active scan card).

        Returns the most recent session in 'processing' status, or None when
        no scan is running.
        """
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM scan_sessions WHERE status = 'processing' "
                "ORDER BY created_at DESC, id DESC LIMIT 1"
            ).fetchone()
            return ScanSession.from_row(row) if row else None
