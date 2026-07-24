"""Docker asset tests (Phase 6 F3/F4).

These verify the deployment files exist and contain the required configuration.
They do not build or run an image (no Docker in CI here) -- they guard against
the files drifting from the documented contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    path = _ROOT / name
    assert path.is_file(), f"{name} is missing"
    return path.read_text(encoding="utf-8")


# --- Dockerfile -------------------------------------------------------------


def test_dockerfile_exists_and_is_configured() -> None:
    text = _read("Dockerfile")
    assert "FROM python:3.12-slim" in text
    # Chromium + OS deps for Playwright.
    assert "playwright install --with-deps chromium" in text
    # Runs as a non-root user.
    assert "useradd" in text and "USER appuser" in text
    # Starts the app via the entrypoint.
    assert "src.web" in text
    # Container binds 0.0.0.0 (publishes the port) without changing local default.
    assert "APP_HOST=0.0.0.0" in text
    assert "EXPOSE 8000" in text


def test_dockerfile_has_no_privileged_or_root_run() -> None:
    text = _read("Dockerfile")
    assert "--privileged" not in text
    # The final USER directive must be the non-root user.
    users = [ln.split()[1] for ln in text.splitlines() if ln.strip().startswith("USER ")]
    assert users and users[-1] == "appuser"


# --- .dockerignore ----------------------------------------------------------


@pytest.mark.parametrize("entry", [".git", "data/", "tests/", "__pycache__", "*.pyc", ".env"])
def test_dockerignore_excludes_required(entry: str) -> None:
    text = _read(".dockerignore")
    assert entry in text, f".dockerignore should exclude {entry}"


# --- docker-compose.yml -----------------------------------------------------


def test_compose_single_service_with_volume_and_healthcheck() -> None:
    text = _read("docker-compose.yml")
    assert "services:" in text
    # Persistent named volume mounted at the data dir.
    assert "ads-data:/app/data" in text
    assert "volumes:" in text
    # Port published.
    assert "8000:8000" in text
    # Healthcheck hits the liveness endpoint.
    assert "/health" in text
    # Optional .env loading.
    assert "env_file:" in text


def test_compose_defines_exactly_one_service() -> None:
    import re

    text = _read("docker-compose.yml")
    # Service keys are indented two spaces under "services:"; count them.
    block = text.split("services:", 1)[1].split("\nvolumes:", 1)[0]
    service_names = re.findall(r"^  (\w[\w-]*):", block, flags=re.MULTILINE)
    assert service_names == ["app"], f"expected a single 'app' service, got {service_names}"
