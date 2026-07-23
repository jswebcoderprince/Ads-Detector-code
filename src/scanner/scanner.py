"""Website Scanner orchestration (FR-006).

Implements docs/SCANNER_ENGINE.md. Wraps ``BrowserSession`` with the
behaviour the scan queue depends on:

  - Bounded concurrency, from ``Config.scanner_max_concurrent_scans``.
    docs/KNOWN_LIMITATIONS.md Section 9 notes that browser instances are the
    binding resource constraint when scanning at volume.
  - Per-domain failure isolation. Every expected failure becomes a failed
    ``ScanOutcome``, never an exception that ends the run
    (docs/SYSTEM_ARCHITECTURE.md Section 18).
  - A retry for transient failures only. Timeouts and network errors are
    often transient; a site that refuses connections is not, and retrying it
    only wastes time and looks more like abuse.

The public surface is synchronous (``scan_domains``) because the rest of the
application -- repositories, queue runner -- is synchronous. Async is an
implementation detail of the browser layer and stops at this boundary.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional, Sequence

from src.scanner.browser import BrowserSession
from src.scanner.exceptions import (
    BrowserUnavailableError,
    NavigationError,
    ScanTimeoutError,
    ScannerError,
)
from src.scanner.models import (
    STATUS_BLOCKED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    ScanArtifacts,
    ScanOutcome,
    looks_blocked,
)
from src.utils.logger import get_logger, log_with_context

logger = get_logger("scanner")

# Only these are retried; see module docstring.
_RETRYABLE = (ScanTimeoutError, NavigationError)


class WebsiteScanner:
    """Scans domains with bounded concurrency and isolated failures."""

    def __init__(
        self,
        user_agent: str,
        timeout_seconds: int,
        max_concurrent_scans: int,
        max_retries: int = 1,
        headless: bool = True,
        allow_http_fallback: bool = True,
    ) -> None:
        if max_concurrent_scans < 1:
            raise ValueError("max_concurrent_scans must be at least 1.")

        self._user_agent = user_agent
        self._timeout_seconds = timeout_seconds
        self._max_concurrent_scans = max_concurrent_scans
        self._max_retries = max(0, max_retries)
        self._headless = headless
        self._allow_http_fallback = allow_http_fallback

    def scan_domains(self, domains: Sequence[str]) -> list[ScanOutcome]:
        """Scan every domain and return one outcome each, in input order.

        Raises:
            BrowserUnavailableError: the browser could not be launched at
                all. This is an environment failure, not a per-site failure,
                so it propagates rather than producing N identical failures.
        """
        if not domains:
            return []

        return asyncio.run(self._scan_all(domains))

    async def _scan_all(self, domains: Sequence[str]) -> list[ScanOutcome]:
        semaphore = asyncio.Semaphore(self._max_concurrent_scans)

        async with BrowserSession(
            user_agent=self._user_agent,
            timeout_seconds=self._timeout_seconds,
            headless=self._headless,
            allow_http_fallback=self._allow_http_fallback,
        ) as session:

            async def scan_one(domain: str) -> ScanOutcome:
                async with semaphore:
                    return await self._scan_with_retry(session, domain)

            log_with_context(
                logger,
                logging.INFO,
                "scan batch started",
                domain_count=len(domains),
                max_concurrent_scans=self._max_concurrent_scans,
            )

            outcomes = await asyncio.gather(
                *(scan_one(domain) for domain in domains),
                return_exceptions=True,
            )

        results: list[ScanOutcome] = []
        for domain, outcome in zip(domains, outcomes):
            if isinstance(outcome, BrowserUnavailableError):
                raise outcome
            if isinstance(outcome, BaseException):
                # An unexpected error still must not lose the domain: record
                # it as failed so the queue can move on and the user can see
                # what happened.
                logger.error(
                    "unexpected scan failure",
                    extra={"context": {"domain": domain, "error": str(outcome)}},
                )
                results.append(
                    ScanOutcome(
                        domain=domain,
                        status=STATUS_FAILED,
                        error_message="An unexpected error occurred while scanning.",
                    )
                )
                continue
            results.append(outcome)

        succeeded = sum(1 for outcome in results if outcome.succeeded)
        log_with_context(
            logger,
            logging.INFO,
            "scan batch finished",
            domain_count=len(results),
            completed=succeeded,
            failed=len(results) - succeeded,
        )

        return results

    async def _scan_with_retry(self, session: BrowserSession, domain: str) -> ScanOutcome:
        attempt = 0
        last_error: Optional[ScannerError] = None

        while attempt <= self._max_retries:
            try:
                artifacts = await session.capture(domain)
                return self._outcome_for(domain, artifacts)
            except BrowserUnavailableError:
                # Environment failure -- do not retry, do not swallow.
                raise
            except _RETRYABLE as exc:
                last_error = exc
                attempt += 1
                if attempt > self._max_retries:
                    break
                log_with_context(
                    logger,
                    logging.WARNING,
                    "scan failed, retrying",
                    domain=domain,
                    attempt=attempt,
                    error=str(exc),
                )
            except ScannerError as exc:
                last_error = exc
                break

        log_with_context(
            logger,
            logging.WARNING,
            "scan failed",
            domain=domain,
            error=str(last_error),
        )
        return ScanOutcome(
            domain=domain,
            status=STATUS_FAILED,
            error_message=str(last_error) if last_error else "Scan failed.",
        )

    def _outcome_for(self, domain: str, artifacts: ScanArtifacts) -> ScanOutcome:
        """Classify captured artifacts into completed / blocked / failed.

        A blank page or a bot-block page both look superficially like a
        successful scan with no ad tech, but neither is: recording either as
        completed-with-no-detections would be indistinguishable from a genuine
        "this site runs no ad tech" result, which is a materially different --
        and commercially load-bearing -- finding.
        """
        if artifacts.is_empty():
            return ScanOutcome(
                domain=domain,
                status=STATUS_FAILED,
                error_message="The site loaded but returned no readable content.",
                duration_ms=artifacts.load_time_ms,
            )

        block_reason = looks_blocked(artifacts)
        if block_reason is not None:
            # Blocked is terminal and not retried: an immediate retry in the
            # same session hits the same wall, and retrying looks more like
            # abuse. The partial artifacts are still attached for diagnostics.
            return ScanOutcome(
                domain=domain,
                status=STATUS_BLOCKED,
                artifacts=artifacts,
                error_message=block_reason,
                duration_ms=artifacts.load_time_ms,
            )

        return ScanOutcome(
            domain=domain,
            status=STATUS_COMPLETED,
            artifacts=artifacts,
            duration_ms=artifacts.load_time_ms,
        )
