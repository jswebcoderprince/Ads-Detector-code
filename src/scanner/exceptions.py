"""Typed exceptions for the Scanner Engine.

Per docs/ERROR_HANDLING.md, a scan failure must be classified rather than
surfaced as a raw browser exception, so the queue can record *why* a domain
failed and the dashboard can explain it to the user.

These are raised inside a single website's scan and are caught by
``WebsiteScanner``, which converts them into a failed ``ScanOutcome``. They
must never escape to abort a whole scan session -- see
docs/SYSTEM_ARCHITECTURE.md Section 18.
"""

from __future__ import annotations


class ScannerError(Exception):
    """Base class for all scanning failures."""


class BrowserUnavailableError(ScannerError):
    """Playwright or its browser binaries are not installed or failed to launch.

    Unlike the other errors here this is an environment problem, not a
    property of the scanned site, so it aborts the run rather than being
    recorded per-domain: every subsequent domain would fail identically.
    """


class ScanTimeoutError(ScannerError):
    """The page did not finish loading within the configured timeout."""


class NavigationError(ScannerError):
    """The browser could not reach the site (DNS failure, refused, TLS error)."""
