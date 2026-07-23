"""Tests for the browser navigation / HTTP-fallback seam (item 6).

These drive ``BrowserSession._goto_with_fallback`` against a fake Playwright
page, so the https->http fallback logic is unit-tested without launching a
real browser (docs/TESTING.md: unit tests must not depend on external sites).
"""

from __future__ import annotations

import asyncio

import pytest

from src.scanner.browser import BrowserSession
from src.scanner.exceptions import NavigationError, ScanTimeoutError


class FakePage:
    """Records goto() calls and replays a scripted result per URL scheme."""

    def __init__(self, behaviour: dict[str, object]) -> None:
        self._behaviour = behaviour
        self.goto_urls: list[str] = []

    def set_default_timeout(self, _ms: int) -> None:  # pragma: no cover - trivial
        pass

    def on(self, _event: str, _handler) -> None:  # pragma: no cover - trivial
        pass

    async def goto(self, url: str, timeout=None, wait_until=None):
        self.goto_urls.append(url)
        scheme = "https" if url.startswith("https://") else "http"
        outcome = self._behaviour.get(scheme, "ok")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # stand-in for a Response


def session() -> BrowserSession:
    return BrowserSession(user_agent="UA", timeout_seconds=5, allow_http_fallback=True)


def run(coro):
    return asyncio.run(coro)


def test_https_success_does_not_fall_back() -> None:
    page = FakePage({"https": "RESPONSE"})
    result = run(session()._goto_with_fallback(page, "example.com", None))

    assert result == "RESPONSE"
    assert page.goto_urls == ["https://example.com"]


def test_connection_failure_falls_back_to_http() -> None:
    page = FakePage({"https": ConnectionError("net::ERR_CONNECTION_REFUSED"), "http": "RESPONSE"})
    result = run(session()._goto_with_fallback(page, "example.com", None))

    assert result == "RESPONSE"
    assert page.goto_urls == ["https://example.com", "http://example.com"]


def test_timeout_is_not_retried_over_http() -> None:
    page = FakePage({"https": TimeoutError("Timeout 5000ms exceeded")})
    with pytest.raises(ScanTimeoutError):
        run(session()._goto_with_fallback(page, "example.com", None))

    # http was never attempted -- a reachable-but-slow site would just time
    # out again and double the wait.
    assert page.goto_urls == ["https://example.com"]


def test_both_schemes_failing_raises_navigation_error() -> None:
    page = FakePage({"https": ConnectionError("refused"), "http": ConnectionError("refused")})
    with pytest.raises(NavigationError, match="https or http"):
        run(session()._goto_with_fallback(page, "example.com", None))


def test_fallback_disabled_does_not_retry() -> None:
    disabled = BrowserSession(user_agent="UA", timeout_seconds=5, allow_http_fallback=False)
    page = FakePage({"https": ConnectionError("refused")})
    with pytest.raises(NavigationError):
        run(disabled._goto_with_fallback(page, "example.com", None))

    assert page.goto_urls == ["https://example.com"]


def test_explicit_url_is_not_overridden_by_fallback() -> None:
    page = FakePage({"https": ConnectionError("refused")})
    with pytest.raises(NavigationError):
        run(session()._goto_with_fallback(page, "example.com", "https://example.com/path"))

    # An explicitly supplied URL is used as-is; no http guess is made.
    assert page.goto_urls == ["https://example.com/path"]
