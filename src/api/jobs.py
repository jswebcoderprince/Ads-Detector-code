"""Background scan execution for the API (FR-005 start/stop/progress).

A scan of thousands of domains cannot run inside an HTTP request, so
``POST /api/scans/{id}/start`` hands the work to a launcher that runs it in a
background thread and returns immediately; the client polls
``GET /api/scans/{id}/progress`` (PHASE3_DECISIONS.md D-3).

``ScanLauncher`` is the interface the router depends on. ``ThreadScanLauncher``
is the real, threaded implementation. Tests inject a fake launcher so the API
can be tested deterministically without a browser or background threads --
the same seam the scanner layer uses.

Cancellation is cooperative: ``stop`` sets a per-scan flag that the queue
runner checks between batches (``should_cancel``), so a stop takes effect at
the next batch boundary rather than killing work mid-write.
"""

from __future__ import annotations

import threading
from typing import Callable, Protocol

from src.scanner.queue_runner import ScanQueueRunner
from src.utils.logger import get_logger

logger = get_logger("api")


class ScanLauncher(Protocol):
    def start(self, scan_id: int) -> bool:
        """Begin running a scan in the background. False if already running."""
        ...

    def stop(self, scan_id: int) -> bool:
        """Request cancellation. False if the scan is not running."""
        ...

    def is_running(self, scan_id: int) -> bool: ...


class ThreadScanLauncher:
    """Runs each scan in its own daemon thread with a cancel flag.

    Single-process only, matching the application's local-tool scope. A
    ``runner_factory`` builds a fresh ``ScanQueueRunner`` per scan so each
    thread uses its own repositories/connections.
    """

    def __init__(self, runner_factory: Callable[[], ScanQueueRunner]) -> None:
        self._runner_factory = runner_factory
        self._threads: dict[int, threading.Thread] = {}
        self._cancels: dict[int, threading.Event] = {}
        self._lock = threading.Lock()

    def start(self, scan_id: int) -> bool:
        with self._lock:
            if self.is_running(scan_id):
                return False
            cancel = threading.Event()
            thread = threading.Thread(target=self._run, args=(scan_id, cancel), daemon=True)
            self._cancels[scan_id] = cancel
            self._threads[scan_id] = thread
            thread.start()
            return True

    def stop(self, scan_id: int) -> bool:
        with self._lock:
            cancel = self._cancels.get(scan_id)
            if cancel is None:
                return False
            cancel.set()
            return True

    def is_running(self, scan_id: int) -> bool:
        thread = self._threads.get(scan_id)
        return thread is not None and thread.is_alive()

    def _run(self, scan_id: int, cancel: threading.Event) -> None:
        try:
            runner = self._runner_factory()
            runner.run_scan_session(scan_id, should_cancel=cancel.is_set)
        except Exception as exc:  # pragma: no cover - background best effort
            logger.error(
                "background scan failed",
                extra={"context": {"scan_id": scan_id, "error": str(exc)}},
            )
        finally:
            with self._lock:
                self._threads.pop(scan_id, None)
                self._cancels.pop(scan_id, None)
