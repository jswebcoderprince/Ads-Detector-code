"""Tests for the result query service (FR-011 / FR-012)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import (
    DetectionRepository,
    ScanResultRepository,
    ScanSessionRepository,
    StarRepository,
    TagRepository,
    WebsiteRepository,
)
from src.services.result_query import PagedResults, ResultFilter, ResultQueryService


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "rq.db"))
    database.initialize()
    return database


@pytest.fixture()
def scan_id(db: Database) -> int:
    return ScanSessionRepository(db).create(scan_name="Test", total_domains=0).id


def seed_website(
    db: Database,
    scan_id: int,
    domain: str,
    *,
    ads: bool = True,
    confidence: int | None = None,
    level: str | None = None,
    prospect: int | None = None,
    classification: str | None = None,
    platforms: tuple[str, ...] = (),
    starred: bool = False,
) -> int:
    """Create one website + its scan_result + detections; return website_id."""
    website = WebsiteRepository(db).create(domain=domain)
    ScanResultRepository(db).create(
        website_id=website.id,
        scan_id=scan_id,
        ads_detected=ads,
        confidence_score=confidence,
        confidence_level=level,
        prospect_score=prospect,
        classification=classification,
    )
    for platform in platforms:
        DetectionRepository(db).create(
            website_id=website.id,
            scan_id=scan_id,
            platform=platform,
            evidence="[]",
            confidence=confidence or 90,
        )
    if starred:
        StarRepository(db).star(website.id)
    return website.id


@pytest.fixture()
def populated(db: Database, scan_id: int) -> int:
    seed_website(
        db,
        scan_id,
        "hot-both.com",
        confidence=95,
        level="High",
        prospect=90,
        classification="Hot",
        platforms=("Google Ads", "Meta Pixel"),
        starred=True,
    )
    seed_website(
        db,
        scan_id,
        "google-only.com",
        confidence=88,
        level="High",
        prospect=64,
        classification="Warm",
        platforms=("Google Ads",),
    )
    seed_website(
        db,
        scan_id,
        "meta-only.com",
        confidence=55,
        level="Medium",
        prospect=52,
        classification="Warm",
        platforms=("Meta Pixel",),
    )
    seed_website(
        db, scan_id, "clean.com", ads=False, prospect=0, classification="Cold", platforms=()
    )
    return scan_id


# --- Basic query / pagination -----------------------------------------------


def test_query_returns_all_for_scan(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated))
    assert isinstance(result, PagedResults)
    assert result.total == 4
    assert len(result.rows) == 4


def test_pagination_splits_pages(db: Database, populated) -> None:
    svc = ResultQueryService(db)
    p1 = svc.query(ResultFilter(scan_id=populated, page=1, page_size=2))
    p2 = svc.query(ResultFilter(scan_id=populated, page=2, page_size=2))
    assert len(p1.rows) == 2 and len(p2.rows) == 2
    assert p1.total == 4 and p1.total_pages == 2
    ids = {r.website_id for r in p1.rows} | {r.website_id for r in p2.rows}
    assert len(ids) == 4  # no overlap


def test_platforms_attached_to_rows(db: Database, populated) -> None:
    rows = ResultQueryService(db).query(ResultFilter(scan_id=populated)).rows
    both = next(r for r in rows if r.domain == "hot-both.com")
    assert set(both.platforms) == {"Google Ads", "Meta Pixel"}


# --- Search -----------------------------------------------------------------


def test_search_matches_domain_substring(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated, search="only"))
    domains = {r.domain for r in result.rows}
    assert domains == {"google-only.com", "meta-only.com"}


# --- Sorting ----------------------------------------------------------------


def test_sort_by_domain(db: Database, populated) -> None:
    rows = ResultQueryService(db).query(ResultFilter(scan_id=populated, sort="domain")).rows
    domains = [r.domain for r in rows]
    assert domains == sorted(domains)


def test_sort_by_prospect_score_desc(db: Database, populated) -> None:
    rows = ResultQueryService(db).query(ResultFilter(scan_id=populated, sort="prospect_score")).rows
    scores = [r.prospect_score for r in rows]
    assert scores == sorted(scores, reverse=True)


def test_unknown_sort_key_falls_back_safely(db: Database, populated) -> None:
    # An unrecognized (or injected) sort key must not error or alter the query.
    rows = (
        ResultQueryService(db)
        .query(ResultFilter(scan_id=populated, sort="domain; DROP TABLE websites"))
        .rows
    )
    assert len(rows) == 4


# --- Confidence filter ------------------------------------------------------


def test_filter_by_confidence_level(db: Database, populated) -> None:
    result = ResultQueryService(db).query(
        ResultFilter(scan_id=populated, confidence_levels=["High"])
    )
    assert {r.domain for r in result.rows} == {"hot-both.com", "google-only.com"}


def test_filter_by_multiple_confidence_levels(db: Database, populated) -> None:
    result = ResultQueryService(db).query(
        ResultFilter(scan_id=populated, confidence_levels=["High", "Medium"])
    )
    assert result.total == 3


# --- Prospect score filter --------------------------------------------------


def test_filter_by_min_prospect_score(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated, min_prospect_score=80))
    assert {r.domain for r in result.rows} == {"hot-both.com"}


def test_filter_by_prospect_score_range(db: Database, populated) -> None:
    result = ResultQueryService(db).query(
        ResultFilter(scan_id=populated, min_prospect_score=50, max_prospect_score=79)
    )
    assert {r.domain for r in result.rows} == {"google-only.com", "meta-only.com"}


# --- Ads-detected & star filters --------------------------------------------


def test_filter_ads_detected(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated, ads_detected=True))
    assert result.total == 3
    assert "clean.com" not in {r.domain for r in result.rows}


def test_filter_starred_only(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated, starred=True))
    assert {r.domain for r in result.rows} == {"hot-both.com"}


# --- Platform AND filtering -------------------------------------------------


def test_single_platform_filter(db: Database, populated) -> None:
    result = ResultQueryService(db).query(ResultFilter(scan_id=populated, platforms=["Google Ads"]))
    assert {r.domain for r in result.rows} == {"hot-both.com", "google-only.com"}


def test_platform_and_filter_requires_all(db: Database, populated) -> None:
    """Google Ads AND Meta Pixel -> only sites running BOTH."""
    result = ResultQueryService(db).query(
        ResultFilter(scan_id=populated, platforms=["Google Ads", "Meta Pixel"])
    )
    assert {r.domain for r in result.rows} == {"hot-both.com"}


def test_platform_and_filter_no_matches(db: Database, populated) -> None:
    result = ResultQueryService(db).query(
        ResultFilter(scan_id=populated, platforms=["Google Ads", "TikTok Pixel"])
    )
    assert result.total == 0
    assert result.rows == []


# --- Combined filters -------------------------------------------------------


def test_combined_filters_and_semantics(db: Database, populated) -> None:
    """ads AND High confidence AND score>=80 AND starred -> premium only."""
    result = ResultQueryService(db).query(
        ResultFilter(
            scan_id=populated,
            ads_detected=True,
            confidence_levels=["High"],
            min_prospect_score=80,
            starred=True,
        )
    )
    assert {r.domain for r in result.rows} == {"hot-both.com"}


# --- Count-only -------------------------------------------------------------


def test_count_matches_query_total(db: Database, populated) -> None:
    svc = ResultQueryService(db)
    f = ResultFilter(scan_id=populated, confidence_levels=["High"])
    assert svc.count(f) == svc.query(f).total == 2


def test_count_only_does_not_depend_on_pagination(db: Database, populated) -> None:
    svc = ResultQueryService(db)
    # Count is over the whole filtered set, not one page.
    assert svc.count(ResultFilter(scan_id=populated, page_size=1)) == 4


def test_scan_scoping_isolates_results(db: Database, populated) -> None:
    other_scan = ScanSessionRepository(db).create(scan_name="Other", total_domains=0).id
    seed_website(db, other_scan, "elsewhere.com", platforms=("Google Ads",))

    result = ResultQueryService(db).query(ResultFilter(scan_id=populated))
    assert "elsewhere.com" not in {r.domain for r in result.rows}
    assert result.total == 4


# --- FR-012 tag filtering ---------------------------------------------------


def _tag(db, name):
    return TagRepository(db).create(name).id


def _assign(db, website_id, tag_id):
    TagRepository(db).assign_to_website(website_id, tag_id)


def test_filter_by_single_tag(db, scan_id) -> None:
    a = seed_website(db, scan_id, "a.com")
    b = seed_website(db, scan_id, "b.com")
    seed_website(db, scan_id, "c.com")  # untagged
    hot = _tag(db, "Hot Lead")
    _assign(db, a, hot)
    _assign(db, b, hot)

    res = ResultQueryService(db).query(ResultFilter(scan_id=scan_id, tag_ids=[hot]))
    assert {r.domain for r in res.rows} == {"a.com", "b.com"}


def test_filter_by_multiple_tags_requires_all(db, scan_id) -> None:
    """AND semantics, mirroring platform filtering: must carry every tag."""
    both = seed_website(db, scan_id, "both.com")
    one = seed_website(db, scan_id, "one.com")
    hot = _tag(db, "Hot Lead")
    follow = _tag(db, "Follow Up")
    _assign(db, both, hot)
    _assign(db, both, follow)
    _assign(db, one, hot)  # only one of the two tags

    res = ResultQueryService(db).query(ResultFilter(scan_id=scan_id, tag_ids=[hot, follow]))
    assert {r.domain for r in res.rows} == {"both.com"}


def test_tag_filter_combined_with_platform(db, scan_id) -> None:
    tagged_ads = seed_website(db, scan_id, "match.com", platforms=("Google Ads",))
    tagged_noads = seed_website(db, scan_id, "notech.com", platforms=())
    hot = _tag(db, "Hot Lead")
    _assign(db, tagged_ads, hot)
    _assign(db, tagged_noads, hot)

    res = ResultQueryService(db).query(
        ResultFilter(scan_id=scan_id, tag_ids=[hot], platforms=["Google Ads"])
    )
    assert {r.domain for r in res.rows} == {"match.com"}


def test_tag_filter_combined_with_confidence(db, scan_id) -> None:
    high = seed_website(db, scan_id, "high.com", level="High")
    low = seed_website(db, scan_id, "low.com", level="Low")
    hot = _tag(db, "Hot Lead")
    _assign(db, high, hot)
    _assign(db, low, hot)

    res = ResultQueryService(db).query(
        ResultFilter(scan_id=scan_id, tag_ids=[hot], confidence_levels=["High"])
    )
    assert {r.domain for r in res.rows} == {"high.com"}


def test_tag_filter_combined_with_star(db, scan_id) -> None:
    starred = seed_website(db, scan_id, "star.com", starred=True)
    plain = seed_website(db, scan_id, "plain.com")
    hot = _tag(db, "Hot Lead")
    _assign(db, starred, hot)
    _assign(db, plain, hot)

    res = ResultQueryService(db).query(ResultFilter(scan_id=scan_id, tag_ids=[hot], starred=True))
    assert {r.domain for r in res.rows} == {"star.com"}


def test_tag_filter_combined_with_prospect_score(db, scan_id) -> None:
    hoted = seed_website(db, scan_id, "hi.com", prospect=90)
    coldd = seed_website(db, scan_id, "lo.com", prospect=20)
    hot = _tag(db, "Hot Lead")
    _assign(db, hoted, hot)
    _assign(db, coldd, hot)

    res = ResultQueryService(db).query(
        ResultFilter(scan_id=scan_id, tag_ids=[hot], min_prospect_score=80)
    )
    assert {r.domain for r in res.rows} == {"hi.com"}


def test_tag_filter_empty_result(db, scan_id) -> None:
    seed_website(db, scan_id, "a.com")
    unused = _tag(db, "Never Assigned")

    res = ResultQueryService(db).query(ResultFilter(scan_id=scan_id, tag_ids=[unused]))
    assert res.total == 0
    assert res.rows == []


def test_tag_filter_count_matches_query_total(db, scan_id) -> None:
    a = seed_website(db, scan_id, "a.com")
    b = seed_website(db, scan_id, "b.com")
    seed_website(db, scan_id, "c.com")
    hot = _tag(db, "Hot Lead")
    _assign(db, a, hot)
    _assign(db, b, hot)

    svc = ResultQueryService(db)
    f = ResultFilter(scan_id=scan_id, tag_ids=[hot])
    assert svc.count(f) == svc.query(f).total == 2


def test_tag_filter_is_scan_scoped(db, scan_id) -> None:
    """A tagged website in another scan is not returned for this scan."""
    a = seed_website(db, scan_id, "a.com")
    other = ScanSessionRepository(db).create(scan_name="Other", total_domains=0).id
    b = seed_website(db, other, "elsewhere.com")
    hot = _tag(db, "Hot Lead")
    _assign(db, a, hot)
    _assign(db, b, hot)

    res = ResultQueryService(db).query(ResultFilter(scan_id=scan_id, tag_ids=[hot]))
    assert {r.domain for r in res.rows} == {"a.com"}
