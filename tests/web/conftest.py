"""Fixtures for frontend (HTML) tests: the full app with a fake scan launcher."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.core.config import load_config
from src.database.connection import Database
from src.web.app import create_full_app


class FakeLauncher:
    def start(self, scan_id: int) -> bool:
        return True

    def stop(self, scan_id: int) -> bool:
        return True

    def is_running(self, scan_id: int) -> bool:
        return False


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(database_path=str(tmp_path / "web.db"))
    database.initialize()
    return database


@pytest.fixture()
def client(db: Database) -> TestClient:
    app = create_full_app(db=db, config=load_config(), scan_launcher=FakeLauncher())
    return TestClient(app)
