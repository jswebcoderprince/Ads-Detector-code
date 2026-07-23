"""Tests for Scanner Engine orchestration.

These exercise ``WebsiteScanner``'s contract -- concurrency limiting, retry
policy, and failure isolation -- against a stub browser session rather than
a real one. docs/TESTING.md calls for unit tests that do not depend on
external websites; a test that scanned live sites would be slow,
non-deterministic, and would fail whenever a third party changed their page.
"""

from __future__ import annotations

import asyncio

import pytest

from src.scanner import scanner as scanner_module
from src.scanner.exceptions import (
    BrowserUnavailableError,
    NavigationError,
    ScanTimeoutError,
)
from src.scanner.models import STATUS_BLOCKED, ScanArtifacts, looks_blocked
from src.scanner.scanner import WebsiteScanner


class StubSession:
    """Stands in for BrowserSession, driven by a per-domain script."""

    def __init__(self, behaviours: dict[str, object]) -> None:
        self._behaviours = behaviours
        self.calls: list[str] = []
        self.concurrent = 0
        self.max_concurrent = 0

    async def __aenter__(self) -> "StubSession":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        return None

    async def close(self) -> None:
        return None

    async def capture(self, domain: str, url: str | None = None) -> ScanArtifacts:
        self.calls.append(domain)
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            # Yield control so overlapping scans can actually overlap.
            await asyncio.sleep(0.01)

            behaviour = self._behaviours.get(domain, "ok")

            if isinstance(behaviour, list):
                behaviour = behaviour.pop(0) if behaviour else "ok"

            if isinstance(behaviour, Exception):
                raise behaviour
            if behaviour == "empty":
                return ScanArtifacts(domain=domain)
            if behaviour == "blocked_status":
                return ScanArtifacts(
                    domain=domain, status_code=403, html="<html><body>nope</body></html>"
                )
            if behaviour == "blocked_challenge":
                return ScanArtifacts(
                    domain=domain,
                    status_code=200,
                    html="<html><title>Just a moment...</title></html>",
                )
            return ScanArtifacts(
                domain=domain,
                html="<html></html>",
                request_urls=[f"https://{domain}/app.js"],
            )
        finally:
            self.concurrent -= 1


@pytest.fixture()
def install_stub(monkeypatch):
    def _install(behaviours: dict[str, object]) -> StubSession:
        stub = StubSession(behaviours)
        monkeypatch.setattr(scanner_module, "BrowserSession", lambda **_kwargs: stub)
        return stub

    return _install


def make_scanner(**overrides: object) -> WebsiteScanner:
    kwargs: dict[str, object] = {
        "user_agent": "AdsDetectorBot/1.0",
        "timeout_seconds": 5,
        "max_concurrent_scans": 3,
        "max_retries": 1,
    }
    kwargs.update(overrides)
    return WebsiteScanner(**kwargs)  # type: ignore[arg-type]


def test_empty_input_returns_empty_without_launching_browser() -> None:
    assert make_scanner().scan_domains([]) == []


def test_successful_scan_returns_artifacts(install_stub) -> None:
    install_stub({})
    outcomes = make_scanner().scan_domains(["example.com"])

    assert len(outcomes) == 1
    assert outcomes[0].succeeded
    assert outcomes[0].artifacts is not None
    assert outcomes[0].artifacts.domain == "example.com"


def test_one_failure_does_not_stop_the_batch(install_stub) -> None:
    """docs/SYSTEM_ARCHITECTURE.md Section 18: failures must be isolated."""
    install_stub({"broken.com": NavigationError("DNS failure")})

    outcomes = make_scanner(max_retries=0).scan_domains(["good1.com", "broken.com", "good2.com"])

    by_domain = {outcome.domain: outcome for outcome in outcomes}
    assert by_domain["good1.com"].succeeded
    assert by_domain["good2.com"].succeeded
    assert not by_domain["broken.com"].succeeded
    assert "DNS failure" in (by_domain["broken.com"].error_message or "")


def test_outcomes_returned_in_input_order(install_stub) -> None:
    install_stub({})
    domains = [f"site{index}.com" for index in range(6)]
    outcomes = make_scanner().scan_domains(domains)

    assert [outcome.domain for outcome in outcomes] == domains


def test_concurrency_is_bounded(install_stub) -> None:
    """Browser instances are the binding constraint per KNOWN_LIMITATIONS §9."""
    stub = install_stub({})
    make_scanner(max_concurrent_scans=2).scan_domains([f"site{index}.com" for index in range(8)])

    assert stub.max_concurrent <= 2


def test_timeout_is_retried_then_recorded_as_failure(install_stub) -> None:
    stub = install_stub({"slow.com": [ScanTimeoutError("timed out")] * 5})

    outcomes = make_scanner(max_retries=2).scan_domains(["slow.com"])

    assert not outcomes[0].succeeded
    assert stub.calls.count("slow.com") == 3  # initial attempt + 2 retries


def test_transient_failure_can_succeed_on_retry(install_stub) -> None:
    stub = install_stub({"flaky.com": [ScanTimeoutError("timed out"), "ok"]})

    outcomes = make_scanner(max_retries=1).scan_domains(["flaky.com"])

    assert outcomes[0].succeeded
    assert stub.calls.count("flaky.com") == 2


def test_browser_unavailable_aborts_the_run(install_stub) -> None:
    """An environment failure must not be recorded N times as site failures."""
    install_stub({"a.com": BrowserUnavailableError("playwright missing")})

    with pytest.raises(BrowserUnavailableError):
        make_scanner().scan_domains(["a.com", "b.com"])


def test_blank_page_counts_as_a_failure(install_stub) -> None:
    """A site that loads but yields nothing is not 'no ad tech found'."""
    install_stub({"blank.com": "empty"})

    outcomes = make_scanner(max_retries=0).scan_domains(["blank.com"])

    assert not outcomes[0].succeeded
    assert "no readable content" in (outcomes[0].error_message or "")


def test_unexpected_error_is_contained(install_stub) -> None:
    """Even an unanticipated exception must not lose the domain."""
    install_stub({"weird.com": RuntimeError("something odd")})

    outcomes = make_scanner(max_retries=0).scan_domains(["weird.com"])

    assert len(outcomes) == 1
    assert not outcomes[0].succeeded


def test_rejects_invalid_concurrency() -> None:
    with pytest.raises(ValueError):
        make_scanner(max_concurrent_scans=0)


# --- Blocked / CAPTCHA detection (D4) ---------------------------------------


def test_blocking_http_status_is_marked_blocked(install_stub) -> None:
    install_stub({"cf.com": "blocked_status"})

    outcome = make_scanner(max_retries=0).scan_domains(["cf.com"])[0]

    assert outcome.status == STATUS_BLOCKED
    assert not outcome.succeeded
    assert "403" in (outcome.error_message or "")


def test_challenge_page_is_marked_blocked(install_stub) -> None:
    install_stub({"cf.com": "blocked_challenge"})

    outcome = make_scanner(max_retries=0).scan_domains(["cf.com"])[0]

    assert outcome.status == STATUS_BLOCKED
    assert "CAPTCHA" in (outcome.error_message or "") or "challenge" in (
        outcome.error_message or ""
    )


def test_blocked_is_not_retried(install_stub) -> None:
    """A bot wall will not clear on an immediate retry; retrying looks abusive."""
    stub = install_stub({"cf.com": "blocked_status"})

    make_scanner(max_retries=3).scan_domains(["cf.com"])

    assert stub.calls.count("cf.com") == 1


def test_genuine_no_ads_site_is_not_marked_blocked(install_stub) -> None:
    """Guard against over-blocking: a clean site must still complete."""
    install_stub({"clean.com": "ok"})

    outcome = make_scanner(max_retries=0).scan_domains(["clean.com"])[0]

    assert outcome.succeeded


@pytest.mark.parametrize("code", [403, 429, 503])
def test_looks_blocked_on_blocking_status_codes(code: int) -> None:
    artifacts = ScanArtifacts(domain="x.com", status_code=code, html="<html>x</html>")
    assert looks_blocked(artifacts) is not None


@pytest.mark.parametrize(
    "marker",
    [
        "Just a moment...",
        "Attention Required! | Cloudflare",
        "Please verify you are a human",
        "Access denied",
    ],
)
def test_looks_blocked_on_challenge_markers(marker: str) -> None:
    artifacts = ScanArtifacts(
        domain="x.com", status_code=200, html=f"<html><body>{marker}</body></html>"
    )
    assert looks_blocked(artifacts) is not None


def test_looks_blocked_returns_none_for_normal_page() -> None:
    artifacts = ScanArtifacts(
        domain="x.com",
        status_code=200,
        html="<html><body>Welcome to our shop</body></html>",
        request_urls=["https://www.facebook.com/tr?id=1"],
    )
    assert looks_blocked(artifacts) is None
