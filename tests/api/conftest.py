"""Shared fixtures for API tests.

Builds the app with an in-memory-style temp database and a fake scan launcher,
so the whole API surface is exercised through the real FastAPI stack without
threads, a browser, or network access.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import load_config
from src.database.connection import Database


class FakeLauncher:
    """Records start/stop calls and flips session status, no real scanning."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._running: set[int] = set()
        self.started: list[int] = []
        self.stopped: list[int] = []

    def start(self, scan_id: int) -> bool:
        if scan_id in self._running:
            return False
        self._running.add(scan_id)
        self.started.append(scan_id)
        from src.database.repository import ScanSessionRepository

        ScanSessionRepository(self._db).update_status(scan_id, status="processing")
        return True

    def stop(self, scan_id: int) -> bool:
        if scan_id not in self._running:
            return False
        self._running.discard(scan_id)
        self.stopped.append(scan_id)
        from src.database.repository import ScanSessionRepository

        ScanSessionRepository(self._db).update_status(scan_id, status="cancelled")
        return True

    def is_running(self, scan_id: int) -> bool:
        return scan_id in self._running


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "api.db"))
    database.initialize()
    return database


@pytest.fixture()
def launcher(db: Database) -> FakeLauncher:
    return FakeLauncher(db)


@pytest.fixture()
def client(db: Database, launcher: FakeLauncher) -> TestClient:
    config = load_config()
    app = create_app(db=db, config=config, scan_launcher=launcher)
    return TestClient(app)
