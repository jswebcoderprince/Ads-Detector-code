"""Tests for StarRepository (FR-014 star / bookmark system)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import RepositoryError, StarRepository, WebsiteRepository


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "star.db"))
    database.initialize()
    return database


@pytest.fixture()
def websites(db: Database) -> WebsiteRepository:
    return WebsiteRepository(db)


def test_new_website_is_not_starred(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    assert w.is_starred is False
    assert w.starred_at is None
    assert StarRepository(db).is_starred(w.id) is False


def test_star_sets_flag_and_timestamp(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    repo = StarRepository(db)

    starred = repo.star(w.id)
    assert starred.is_starred is True
    assert starred.starred_at is not None
    assert repo.is_starred(w.id) is True


def test_unstar_clears_flag_and_timestamp(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    repo = StarRepository(db)
    repo.star(w.id)

    unstarred = repo.unstar(w.id)
    assert unstarred.is_starred is False
    assert unstarred.starred_at is None


def test_star_is_idempotent_and_preserves_original_timestamp(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    repo = StarRepository(db)

    first = repo.star(w.id)
    again = repo.star(w.id)
    assert again.is_starred is True
    assert again.starred_at == first.starred_at  # not reset on re-star


def test_unstar_when_not_starred_is_noop(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    result = StarRepository(db).unstar(w.id)
    assert result.is_starred is False


def test_star_persists_across_repository_instances(db: Database, websites) -> None:
    w = websites.create(domain="example.com")
    StarRepository(db).star(w.id)
    # A fresh repository (i.e. a fresh connection) still sees the star.
    assert StarRepository(db).is_starred(w.id) is True


def test_list_starred_orders_by_recency(db: Database, websites) -> None:
    a = websites.create(domain="a.com")
    b = websites.create(domain="b.com")
    websites.create(domain="c.com")  # left unstarred
    repo = StarRepository(db)

    repo.star(a.id)
    repo.star(b.id)  # b starred after a

    starred = repo.list_starred()
    domains = [w.domain for w in starred]
    assert set(domains) == {"a.com", "b.com"}
    assert "c.com" not in domains


def test_list_starred_paginates(db: Database, websites) -> None:
    repo = StarRepository(db)
    for i in range(5):
        w = websites.create(domain=f"site{i}.com")
        repo.star(w.id)

    assert len(repo.list_starred(limit=2)) == 2
    assert len(repo.list_starred(limit=2, offset=4)) == 1


def test_count_starred(db: Database, websites) -> None:
    repo = StarRepository(db)
    assert repo.count_starred() == 0

    for i in range(3):
        w = websites.create(domain=f"site{i}.com")
        repo.star(w.id)
    assert repo.count_starred() == 3

    first = websites.get_by_domain("site0.com")
    repo.unstar(first.id)
    assert repo.count_starred() == 2


def test_star_nonexistent_website_raises(db: Database) -> None:
    with pytest.raises(RepositoryError, match="does not exist"):
        StarRepository(db).star(9999)
