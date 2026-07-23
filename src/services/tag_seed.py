"""Default tag seeding for a fresh installation (Phase 4.1 polish).

Seeds a small set of prospect-workflow tags so a brand-new database is usable
without the user having to invent a tagging scheme first. Reuses
``TagRepository`` -- no bespoke SQL, no schema change (tags already exist).

Idempotent and non-destructive: seeding runs only when the ``tags`` table is
empty, so it is safe to call on every startup, never creates duplicates, and
never touches a user's own tags (if any tag already exists, seeding is a
no-op). This is invoked from the application entrypoint, not the app factory,
so tests and the API construct an app with an empty tag set unless they seed
explicitly.
"""

from __future__ import annotations

from src.database.connection import Database
from src.database.repository import TagRepository
from src.utils.logger import get_logger

logger = get_logger("services")

DEFAULT_TAGS: tuple[str, ...] = (
    "Hot Lead",
    "Warm Lead",
    "Review Later",
    "Contacted",
    "Not Interested",
)


def seed_default_tags(db: Database) -> list[str]:
    """Seed the default tags if none exist yet; return the names created.

    Returns an empty list when tags already exist (existing tags are left
    untouched), so repeated calls after the first are no-ops.
    """
    repo = TagRepository(db)
    if repo.list_all():
        return []
    created: list[str] = []
    for name in DEFAULT_TAGS:
        repo.get_or_create(name)
        created.append(name)
    if created:
        logger.info("seeded default tags", extra={"context": {"count": len(created)}})
    return created
