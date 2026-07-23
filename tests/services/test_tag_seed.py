"""Tests for default tag seeding (Phase 4.1 polish)."""

from __future__ import annotations

import pytest

from src.database.connection import Database
from src.database.repository import TagRepository
from src.services.tag_seed import DEFAULT_TAGS, seed_default_tags


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "seed.db"))
    database.initialize()
    return database


def test_seeds_defaults_on_fresh_database(db: Database) -> None:
    created = seed_default_tags(db)
    assert created == list(DEFAULT_TAGS)
    names = {t.tag_name for t in TagRepository(db).list_all()}
    assert names == set(DEFAULT_TAGS)


def test_repeated_seeding_creates_no_duplicates(db: Database) -> None:
    seed_default_tags(db)
    second = seed_default_tags(db)
    assert second == []
    names = [t.tag_name for t in TagRepository(db).list_all()]
    assert sorted(names) == sorted(DEFAULT_TAGS)
    assert len(names) == len(set(names))  # no duplicates


def test_existing_user_tags_left_untouched(db: Database) -> None:
    TagRepository(db).create("My Custom Tag")
    created = seed_default_tags(db)
    assert created == []  # defaults not added when tags already exist
    names = {t.tag_name for t in TagRepository(db).list_all()}
    assert names == {"My Custom Tag"}
