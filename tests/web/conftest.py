"""Fixtures for frontend (HTML) tests: the full app with a fake scan launcher."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.core.config import load_config
from src.database.connection import Database
from src.web.app import create_full_app


class FakeLauncher:
    """Stands in for the real launcher: marks the session 'processing' on start
    (as the real launcher does) without running a browser."""

    def __init__(self, db) -> None:
        self._db = db
        self.started: list[int] = []
        self.stopped: list[int] = []

    def start(self, scan_id: int) -> bool:
        from src.database.repository import ScanSessionRepository

        self.started.append(scan_id)
        ScanSessionRepository(self._db).update_status(scan_id, status="processing")
        return True

    def stop(self, scan_id: int) -> bool:
        from src.database.repository import ScanSessionRepository

        self.stopped.append(scan_id)
        ScanSessionRepository(self._db).update_status(scan_id, status="cancelled")
        return True

    def is_running(self, scan_id: int) -> bool:
        return False


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "web.db"))
    database.initialize()
    return database


@pytest.fixture()
def launcher(db: Database) -> FakeLauncher:
    return FakeLauncher(db)


@pytest.fixture()
def client(db: Database, launcher: FakeLauncher) -> TestClient:
    app = create_full_app(db=db, config=load_config(), scan_launcher=launcher)
    return TestClient(app)
