"""SQLite connection management and database initialization.

Per docs/DATABASE_DESIGN.md Section 4 ("Database Architecture") and
docs/AI_IMPLEMENTATION_RULES.md Section 5 ("Database Rules": maintain foreign
keys, use migrations for changes), this module is the single place that
opens connections to ``ads_detector.db`` and applies the schema. No other
module should call ``sqlite3.connect`` directly.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from src.database.migrations import apply_migrations
from src.database.schema import INDEX_STATEMENTS, SCHEMA_STATEMENTS
from src.utils.logger import get_logger

logger = get_logger("database")


class DatabaseConnectionError(Exception):
    """Raised when the database cannot be opened or initialized."""


class Database:
    """Owns the SQLite connection lifecycle for Ads Detector.

    Usage:
        db = Database(database_path="ads_detector.db")
        db.initialize()
        with db.connect() as conn:
            conn.execute(...)
    """

    def __init__(self, database_path: str) -> None:
        self._database_path = database_path

    @property
    def database_path(self) -> str:
        return self._database_path

    def initialize(self) -> None:
        """Create the database file and all tables/indexes if they do not exist.

        Safe to call on every application startup: all schema statements use
        ``IF NOT EXISTS`` and migrations are recorded by version, so the whole
        operation is idempotent.

        Migrations run *before* the index statements, because an index may
        reference a column that only a migration adds to an older database.

        Atomicity: an explicit ``BEGIN`` wraps schema creation, migrations, and
        indexes in a single transaction. Without it, Python's ``sqlite3``
        module auto-commits DDL (``CREATE``/``ALTER``) outside the transaction,
        so a migration that failed midway would leave earlier migrations'
        column changes committed while their version rows rolled back --
        corrupting the schema-vs-recorded-version invariant. With the explicit
        ``BEGIN``, a failure anywhere rolls the whole operation back untouched.
        """
        Path(self._database_path).parent.mkdir(parents=True, exist_ok=True)

        try:
            with self.connect() as conn:
                conn.execute("BEGIN")
                for statement in SCHEMA_STATEMENTS:
                    conn.execute(statement)
                apply_migrations(conn)
                for statement in INDEX_STATEMENTS:
                    conn.execute(statement)
                conn.commit()
        except sqlite3.Error as exc:
            logger.error(
                "database initialization failed",
                extra={"context": {"database_path": self._database_path}},
            )
            raise DatabaseConnectionError(
                "Unable to open database. Please restart the application."
            ) from exc

        logger.info(
            "database initialized",
            extra={"context": {"database_path": self._database_path}},
        )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a SQLite connection with foreign key enforcement enabled.

        Rolls back on unhandled exception, always closes the connection.
        """
        conn = sqlite3.connect(self._database_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
        except sqlite3.Error:
            conn.rollback()
            logger.error(
                "database transaction rolled back",
                extra={"context": {"database_path": self._database_path}},
            )
            raise
        finally:
            conn.close()
