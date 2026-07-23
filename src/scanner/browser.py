"""Playwright browser automation for artifact capture (FR-006).

Implements docs/PLAYWRIGHT_ENGINE.md. This module is the only place that
touches Playwright; everything above it works with ``ScanArtifacts``, which
keeps the browser swappable and lets the rest of the pipeline be tested
without installing browser binaries.

Why a real browser rather than an HTTP fetch: docs/TECH_STACK.md ("Browser
Automation") notes that most advertising and tracking technologies only
become observable after JavaScript executes -- a pixel that is injected by a
tag manager at runtime is invisible to a plain HTML fetch.

Security posture, per docs/SYSTEM_ARCHITECTURE.md Section 15 and
docs/AI_IMPLEMENTATION_RULES.md Section 10 ("Browser Security"): scanned
sites are untrusted. Each scan runs in a fresh, isolated browser context;
downloads are refused; a hard timeout bounds every navigation; and page
JavaScript is never evaluated for its return value -- we only observe.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from src.scanner.exceptions import (
    BrowserUnavailableError,
    NavigationError,
    ScanTimeoutError,
)
from src.scanner.models import ScanArtifacts
from src.utils.logger import get_logger, log_with_context

logger = get_logger("scanner")

# Cap on captured inline script text per page. Some sites inline very large
# bundles; detection patterns appear early in practice, and unbounded
# capture would put whole bundles into memory for every concurrent scan.
MAX_INLINE_SCRIPT_CHARS = 200_000
MAX_HTML_CHARS = 2_000_000


def _import_playwright() -> Any:
    """Import Playwright lazily, with an actionable error if it is missing.

    Deferred rather than imported at module scope so that unit tests for
    detection, scoring, and persistence run without Playwright or its
    ~400 MB of browser binaries installed.
    """
    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
    except ImportError as exc:
        raise BrowserUnavailableError(
            "Playwright is not installed. Run: pip install playwright "
            "&& playwright install chromium"
        ) from exc
    return async_playwright


class BrowserSession:
    """Owns a single Chromium instance shared across concurrent page scans.

    Launching a browser costs roughly a second; launching one per domain
    would dominate runtime on a 10,000-domain scan. One browser is launched
    per session and each domain gets its own isolated *context* instead,
    which is cheap and still prevents cookie or storage bleed between sites.
    """

    def __init__(
        self,
        user_agent: str,
        timeout_seconds: int,
        headless: bool = True,
        allow_http_fallback: bool = True,
    ) -> None:
        self._user_agent = user_agent
        self._timeout_ms = timeout_seconds * 1000
        self._headless = headless
        self._allow_http_fallback = allow_http_fallback
        self._playwright: Any = None
        self._browser: Any = None

    async def __aenter__(self) -> "BrowserSession":
        async_playwright = _import_playwright()
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self._headless,
                args=[
                    # Required in containers, where the default sandbox needs
                    # privileges the image does not grant (see docs/DOCKER.md).
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
            )
        except Exception as exc:
            await self.close()
            raise BrowserUnavailableError(
                f"Unable to launch the browser: {exc}. "
                "Confirm browser binaries are installed with: playwright install chromium"
            ) from exc
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Release browser and Playwright resources; never raises."""
        for resource, closer in (
            (self._browser, "close"),
            (self._playwright, "stop"),
        ):
            if resource is None:
                continue
            try:
                await getattr(resource, closer)()
            except Exception as exc:  # pragma: no cover - cleanup best effort
                logger.warning(
                    "browser cleanup failed",
                    extra={"context": {"error": str(exc)}},
                )
        self._browser = None
        self._playwright = None

    async def capture(self, domain: str, url: Optional[str] = None) -> ScanArtifacts:
        """Load one website and capture every signal the ruleset can match.

        Navigates to ``https://`` by default and, if that fails at the
        connection level (DNS/refused/TLS -- not a timeout), falls back once
        to ``http://``, per docs/PLAYWRIGHT_ENGINE.md ("falling back to
        http:// if the secure connection fails") and FR-006 (HTTP + HTTPS
        support). Fallback is skipped when an explicit ``url`` was given.

        Raises:
            ScanTimeoutError: navigation exceeded the configured timeout.
            NavigationError: the site could not be reached over https or http.
        """
        if self._browser is None:
            raise BrowserUnavailableError("Browser session is not started.")

        started = time.monotonic()

        artifacts = ScanArtifacts(domain=domain)
        request_urls: list[str] = []

        context = await self._browser.new_context(
            user_agent=self._user_agent,
            accept_downloads=False,
            ignore_https_errors=True,
        )
        try:
            page = await context.new_page()
            page.set_default_timeout(self._timeout_ms)

            # Recording requests is the single most valuable signal source:
            # tracking beacons show up here even when the injecting script is
            # obfuscated or added at runtime.
            page.on("request", lambda request: request_urls.append(request.url))

            response = await self._goto_with_fallback(page, domain, url)

            # Tags injected asynchronously (tag managers, consent-gated
            # pixels) fire after `load`. A short settle window catches them.
            # Failure here is non-fatal: whatever loaded before the deadline
            # is still valid evidence.
            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            artifacts.final_url = page.url
            artifacts.status_code = response.status if response is not None else None

            if response is not None:
                try:
                    headers = await response.all_headers()
                    artifacts.response_headers = dict(headers)
                except Exception:
                    artifacts.response_headers = {}

            try:
                html = await page.content()
                artifacts.html = html[:MAX_HTML_CHARS]
            except Exception:
                artifacts.html = ""

            artifacts.script_urls = await self._script_urls(page)
            artifacts.inline_scripts = await self._inline_scripts(page)

            try:
                cookies = await context.cookies()
                artifacts.cookie_names = [str(cookie.get("name", "")) for cookie in cookies]
            except Exception:
                artifacts.cookie_names = []

            artifacts.request_urls = request_urls
            artifacts.load_time_ms = int((time.monotonic() - started) * 1000)

            return artifacts
        finally:
            try:
                await context.close()
            except Exception:  # pragma: no cover - cleanup best effort
                pass

    async def _goto_with_fallback(self, page: Any, domain: str, url: Optional[str]) -> Any:
        """Navigate to https, falling back to http on a connection failure.

        A timeout is deliberately *not* retried over http: it means the site
        was reachable but slow, so http would likely time out too and only
        double the wait. A connection-level failure (DNS, refused, TLS) is the
        case http fallback exists for.
        """
        primary = url or f"https://{domain}"
        try:
            return await page.goto(primary, timeout=self._timeout_ms, wait_until="load")
        except Exception as exc:
            message = str(exc)
            if "Timeout" in message or "timeout" in message:
                raise ScanTimeoutError(
                    f"'{domain}' did not finish loading within "
                    f"{self._timeout_ms // 1000} seconds."
                ) from exc

            can_fall_back = (
                self._allow_http_fallback and url is None and primary.startswith("https://")
            )
            if not can_fall_back:
                raise NavigationError(f"Unable to reach '{domain}': {message}") from exc

            fallback = f"http://{domain}"
            log_with_context(
                logger,
                logging.INFO,
                "https navigation failed, retrying over http",
                domain=domain,
                error=message,
            )
            try:
                return await page.goto(fallback, timeout=self._timeout_ms, wait_until="load")
            except Exception as http_exc:
                http_message = str(http_exc)
                if "Timeout" in http_message or "timeout" in http_message:
                    raise ScanTimeoutError(
                        f"'{domain}' did not finish loading within "
                        f"{self._timeout_ms // 1000} seconds."
                    ) from http_exc
                raise NavigationError(
                    f"Unable to reach '{domain}' over https or http: {http_message}"
                ) from http_exc

    async def _script_urls(self, page: Any) -> list[str]:
        """External script `src` URLs present in the rendered DOM."""
        try:
            return await page.eval_on_selector_all("script[src]", "nodes => nodes.map(n => n.src)")
        except Exception:
            return []

    async def _inline_scripts(self, page: Any) -> list[str]:
        """Text content of inline `<script>` blocks, individually truncated."""
        try:
            scripts = await page.eval_on_selector_all(
                "script:not([src])", "nodes => nodes.map(n => n.textContent || '')"
            )
        except Exception:
            return []

        return [str(script)[:MAX_INLINE_SCRIPT_CHARS] for script in scripts if script]
