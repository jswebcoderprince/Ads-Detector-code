"""Result query service (FR-011 result management, FR-012 filtering).

Builds parameterized queries over ``scan_results`` joined with ``websites``
and (for platform filtering) ``detections``, supporting the combinable
filters FR-012 requires plus the pagination, search, and sorting FR-011
requires. The same filter definition drives both the paged ``query`` and the
``count`` used for the live "matching results" counter, so the count can
never disagree with what a subsequent fetch would return.

All values are bound as SQL parameters; user-supplied strings (search terms,
platform names) never enter the SQL text, so the builder is injection-safe.
Sort keys are mapped through a fixed allow-list rather than interpolated.

Scope: results are always scoped to a single ``scan_id`` (a scan's result
set), matching how the dashboard and export operate on one scan at a time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from src.database.connection import Database
from src.utils.logger import get_logger

logger = get_logger("services")

# Allow-listed sort keys -> SQL ORDER BY fragments. Anything not here falls
# back to the default, so a caller can never inject an ORDER BY clause.
_SORT_MAP: dict[str, str] = {
    "domain": "w.domain ASC",
    "prospect_score": "sr.prospect_score DESC",
    "confidence": "sr.confidence_score DESC",
    "scan_date": "sr.created_at DESC",
}
_DEFAULT_SORT = "sr.prospect_score DESC, sr.id ASC"

MAX_PAGE_SIZE = 200


@dataclass
class ResultFilter:
    """A combinable set of result filters (all optional except scan_id).

    Filters combine with AND, per FR-012 ("all conditions must match"). Empty
    / None fields impose no constraint.
    """

    scan_id: int
    search: Optional[str] = None
    ads_detected: Optional[bool] = None
    confidence_levels: list[str] = field(default_factory=list)  # High/Medium/Low
    min_prospect_score: Optional[int] = None
    max_prospect_score: Optional[int] = None
    platforms: list[str] = field(default_factory=list)  # AND: must have ALL
    tag_ids: list[int] = field(default_factory=list)  # AND: must have ALL
    starred: Optional[bool] = None
    statuses: list[str] = field(default_factory=list)  # OR: completed/failed/cancelled
    date_from: Optional[str] = None  # inclusive lower bound on scan_results.created_at
    date_to: Optional[str] = None  # inclusive upper bound (caller supplies full timestamp)
    sort: Optional[str] = None
    page: int = 1
    page_size: int = 50


@dataclass
class ResultRow:
    """One row in the result table (FR-011)."""

    website_id: int
    domain: str
    is_starred: bool
    ads_detected: bool
    confidence_score: Optional[int]
    confidence_level: Optional[str]
    prospect_score: Optional[int]
    classification: Optional[str]
    platforms: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "website_id": self.website_id,
            "domain": self.domain,
            "is_starred": self.is_starred,
            "ads_detected": self.ads_detected,
            "confidence_score": self.confidence_score,
            "confidence_level": self.confidence_level,
            "prospect_score": self.prospect_score,
            "classification": self.classification,
            "platforms": self.platforms,
        }


@dataclass
class PagedResults:
    rows: list[ResultRow]
    total: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        if self.page_size <= 0:
            return 0
        return (self.total + self.page_size - 1) // self.page_size


class ResultQueryService:
    """Executes filtered, paginated result queries."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _where(self, f: ResultFilter) -> tuple[str, list[Any]]:
        """Build the shared WHERE clause and its bound parameters."""
        clauses = ["sr.scan_id = ?"]
        params: list[Any] = [f.scan_id]

        if f.search:
            clauses.append("w.domain LIKE ?")
            params.append(f"%{f.search}%")

        if f.ads_detected is not None:
            clauses.append("sr.ads_detected = ?")
            params.append(int(f.ads_detected))

        if f.confidence_levels:
            placeholders = ", ".join("?" for _ in f.confidence_levels)
            clauses.append(f"sr.confidence_level IN ({placeholders})")
            params.extend(f.confidence_levels)

        if f.min_prospect_score is not None:
            clauses.append("sr.prospect_score >= ?")
            params.append(f.min_prospect_score)

        if f.max_prospect_score is not None:
            clauses.append("sr.prospect_score <= ?")
            params.append(f.max_prospect_score)

        if f.starred is not None:
            clauses.append("w.is_starred = ?")
            params.append(int(f.starred))

        if f.platforms:
            # AND semantics: the website must have EVERY selected platform in
            # this scan. Achieved by counting how many of the requested
            # platforms it matched and requiring that count to equal the
            # number requested.
            placeholders = ", ".join("?" for _ in f.platforms)
            clauses.append(
                "sr.website_id IN ("
                "  SELECT d.website_id FROM detections d"
                f"  WHERE d.scan_id = ? AND d.platform IN ({placeholders})"
                "  GROUP BY d.website_id"
                "  HAVING COUNT(DISTINCT d.platform) = ?"
                ")"
            )
            params.append(f.scan_id)
            params.extend(f.platforms)
            params.append(len(set(f.platforms)))

        if f.tag_ids:
            # AND semantics, mirroring the platform filter: the website must
            # carry EVERY selected tag. Tags live on the website (not per
            # scan), so this subquery is not scan-scoped; the outer query's
            # sr.scan_id still confines results to the current scan.
            placeholders = ", ".join("?" for _ in f.tag_ids)
            clauses.append(
                "sr.website_id IN ("
                "  SELECT wt.website_id FROM website_tags wt"
                f"  WHERE wt.tag_id IN ({placeholders})"
                "  GROUP BY wt.website_id"
                "  HAVING COUNT(DISTINCT wt.tag_id) = ?"
                ")"
            )
            params.extend(f.tag_ids)
            params.append(len(set(f.tag_ids)))

        if f.statuses:
            # OR within the status group; AND with everything else. A result's
            # status is derived from existing columns rather than a new one:
            #   completed -> no error recorded
            #   failed    -> an error was recorded
            #   cancelled -> its parent scan was cancelled
            status_sql: list[str] = []
            for status in f.statuses:
                if status == "completed":
                    status_sql.append("sr.error_message IS NULL")
                elif status == "failed":
                    status_sql.append("sr.error_message IS NOT NULL")
                elif status == "cancelled":
                    status_sql.append(
                        "EXISTS (SELECT 1 FROM scan_sessions ss "
                        "WHERE ss.id = sr.scan_id AND ss.status = 'cancelled')"
                    )
            if status_sql:
                clauses.append("(" + " OR ".join(status_sql) + ")")

        if f.date_from:
            clauses.append("sr.created_at >= ?")
            params.append(f.date_from)

        if f.date_to:
            clauses.append("sr.created_at <= ?")
            params.append(f.date_to)

        return " AND ".join(clauses), params

    def count(self, f: ResultFilter) -> int:
        """Return how many results match the filter (the live counter)."""
        where, params = self._where(f)
        sql = (
            "SELECT COUNT(*) AS n FROM scan_results sr "
            "JOIN websites w ON w.id = sr.website_id "
            f"WHERE {where}"
        )
        with self._db.connect() as conn:
            return int(conn.execute(sql, params).fetchone()["n"])

    def query(self, f: ResultFilter) -> PagedResults:
        """Return one page of matching results, with platforms attached."""
        page = max(1, f.page)
        page_size = max(1, min(MAX_PAGE_SIZE, f.page_size))
        offset = (page - 1) * page_size

        total = self.count(f)
        result_rows = self._fetch_rows(f, limit=page_size, offset=offset)
        return PagedResults(rows=result_rows, total=total, page=page, page_size=page_size)

    def all_rows(self, f: ResultFilter, limit: int) -> list[ResultRow]:
        """Every matching row (up to ``limit``), unpaginated -- for export.

        Shares the exact filter, sort, and row-building of ``query`` (same
        ``_where`` and ``_fetch_rows``), so an export can never diverge from
        what the results table shows for the same filter (FR-012 AC-004). The
        ``limit`` guards against an unbounded fetch (EXPORT_MAX_ROWS).
        """
        return self._fetch_rows(f, limit=max(0, limit), offset=0)

    def _fetch_rows(self, f: ResultFilter, limit: int, offset: int) -> list[ResultRow]:
        """Run the filtered SELECT and attach platforms (shared by query/all_rows)."""
        where, params = self._where(f)
        order_by = _SORT_MAP.get(f.sort or "", _DEFAULT_SORT)
        sql = (
            "SELECT sr.website_id, w.domain, w.is_starred, sr.ads_detected, "
            "sr.confidence_score, sr.confidence_level, sr.prospect_score, "
            "sr.classification "
            "FROM scan_results sr "
            "JOIN websites w ON w.id = sr.website_id "
            f"WHERE {where} "
            f"ORDER BY {order_by} "
            "LIMIT ? OFFSET ?"
        )

        with self._db.connect() as conn:
            rows = conn.execute(sql, [*params, limit, offset]).fetchall()
            website_ids = [row["website_id"] for row in rows]
            platforms_by_website = self._platforms_for(conn, f.scan_id, website_ids)

        return [
            ResultRow(
                website_id=row["website_id"],
                domain=row["domain"],
                is_starred=bool(row["is_starred"]),
                ads_detected=bool(row["ads_detected"]),
                confidence_score=row["confidence_score"],
                confidence_level=row["confidence_level"],
                prospect_score=row["prospect_score"],
                classification=row["classification"],
                platforms=platforms_by_website.get(row["website_id"], []),
            )
            for row in rows
        ]

    def _platforms_for(
        self, conn: Any, scan_id: int, website_ids: list[int]
    ) -> dict[int, list[str]]:
        """Fetch detected platforms for a page of websites in one query.

        Done as a single batched lookup rather than per-row to avoid an
        N+1 query pattern on the results page.
        """
        if not website_ids:
            return {}
        placeholders = ", ".join("?" for _ in website_ids)
        rows = conn.execute(
            f"SELECT website_id, platform FROM detections "
            f"WHERE scan_id = ? AND website_id IN ({placeholders}) "
            f"ORDER BY platform",
            [scan_id, *website_ids],
        ).fetchall()
        out: dict[int, list[str]] = {}
        for row in rows:
            out.setdefault(row["website_id"], []).append(row["platform"])
        return out
