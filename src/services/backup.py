"""Database backup service (FR-009 AC-006).

Produces a consistent, standalone copy of the SQLite database using
``VACUUM INTO``. Unlike a raw file copy, ``VACUUM INTO`` writes a fresh,
defragmented database from a read snapshot, so it is safe to run while the
application is writing (e.g. mid-scan) -- the backup is internally consistent
and the source is never modified.

Design (PHASE4_DECISIONS.md D4-6 and the Stage D constraints):

  - Reuses ``Config.database_backup_dir`` (previously unused). No new table, no
    migration -- a backup is a file on disk, not application state.
  - Never overwrites silently: auto-named backups are timestamped and
    disambiguated with a counter; an explicitly-named target that already
    exists is refused. (SQLite's ``VACUUM INTO`` also errors if the target
    exists, as a final guard.)
  - Validates the destination directory (exists-as-dir / creatable / writable)
    before attempting the backup.
  - Fails safely: on any error a partially-written target is removed and a
    clear ``BackupError`` is raised.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.utils.logger import get_logger, log_with_context
import logging

logger = get_logger("services")


class BackupError(Exception):
    """Raised when a backup cannot be created (bad destination, IO/DB error)."""


@dataclass
class BackupResult:
    file_name: str
    path: str
    size_bytes: int

    def to_dict(self) -> dict:
        return {"file_name": self.file_name, "path": self.path, "size_bytes": self.size_bytes}


class BackupService:
    def __init__(self, database_path: str, backup_dir: str) -> None:
        self._database_path = database_path
        self._backup_dir = backup_dir

    def create_backup(self, filename: Optional[str] = None) -> BackupResult:
        """Create a consistent backup; returns its location and size.

        Args:
            filename: optional explicit file name. If omitted, a timestamped,
                collision-free name is generated. An explicit name that already
                exists is refused (never overwritten).
        """
        if not Path(self._database_path).exists():
            raise BackupError("Source database does not exist yet; nothing to back up.")

        destination = self._ensure_destination()
        target = self._resolve_target(destination, filename)

        try:
            # isolation_level=None: VACUUM cannot run inside a transaction, and
            # the Python driver would otherwise open one implicitly.
            conn = sqlite3.connect(self._database_path, isolation_level=None)
            try:
                conn.execute("VACUUM INTO ?", (str(target),))
            finally:
                conn.close()
        except sqlite3.Error as exc:
            self._cleanup_partial(target)
            log_with_context(
                logger,
                logging.ERROR,
                "database backup failed",
                target=str(target),
                error=str(exc),
            )
            raise BackupError(f"Backup failed: {exc}") from exc

        size = target.stat().st_size
        log_with_context(
            logger,
            logging.INFO,
            "database backup created",
            file_name=target.name,
            size_bytes=size,
        )
        return BackupResult(file_name=target.name, path=str(target), size_bytes=size)

    def list_backups(self) -> list[BackupResult]:
        """Existing backup files in the destination, newest first."""
        directory = Path(self._backup_dir)
        if not directory.is_dir():
            return []
        files = sorted(
            (p for p in directory.glob("*.db") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return [
            BackupResult(file_name=p.name, path=str(p), size_bytes=p.stat().st_size) for p in files
        ]

    # --- internals ----------------------------------------------------------

    def _ensure_destination(self) -> Path:
        directory = Path(self._backup_dir)
        if directory.exists() and not directory.is_dir():
            raise BackupError(f"Backup destination '{directory}' exists but is not a directory.")
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackupError(f"Cannot create backup directory '{directory}': {exc}") from exc
        if not os.access(directory, os.W_OK):
            raise BackupError(f"Backup directory '{directory}' is not writable.")
        return directory

    def _resolve_target(self, directory: Path, filename: Optional[str]) -> Path:
        if filename:
            target = directory / filename
            if target.exists():
                raise BackupError(f"Backup file '{target.name}' already exists; not overwriting.")
            return target

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"ads_detector_backup_{stamp}"
        target = directory / f"{base}.db"
        counter = 1
        while target.exists():  # same-second collisions get a suffix
            target = directory / f"{base}_{counter}.db"
            counter += 1
        return target

    @staticmethod
    def _cleanup_partial(target: Path) -> None:
        if target.exists():
            try:
                target.unlink()
            except OSError:  # pragma: no cover - best effort
                pass
