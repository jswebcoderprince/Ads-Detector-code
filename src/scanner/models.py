"""Data structures produced by the Scanner Engine.

``ScanArtifacts`` is the complete set of raw signals collected from one
website, matching the input categories the Detection Engine expects per
docs/DETECTION_ENGINE.md Section 5 ("Detection Input Data"): HTML, JavaScript
resources, network requests, and cookies. Response headers are included as a
fifth category because docs/CONFIDENCE_SCORING.md lists "Response header
signature" in its evidence weighting table.

The scanner deliberately produces *only* raw observations. All
interpretation happens in the Detection Engine, keeping the two modules
independently testable as docs/AI_IMPLEMENTATION_RULES.md Section 2
("Modularity") requires.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

# Scan outcome states, mirroring the scan_queue status values in
# docs/DATABASE_DESIGN.md Section 7.
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"


@dataclass
class ScanArtifacts:
    """Raw signals captured from a single website."""

    domain: str
    final_url: Optional[str] = None
    status_code: Optional[int] = None
    load_time_ms: Optional[int] = None

    html: str = ""
    script_urls: list[str] = field(default_factory=list)
    inline_scripts: list[str] = field(default_factory=list)
    request_urls: list[str] = field(default_factory=list)
    cookie_names: list[str] = field(default_factory=list)
    response_headers: dict[str, str] = field(default_factory=dict)

    def signal_map(self) -> dict[str, list[str]]:
        """Group artifacts by the rule ``type`` that matches against them.

        Script URLs and inline script bodies are both exposed under
        ``javascript`` because a rule like ``fbq(`` may appear in either an
        external file's URL-identified bundle or an inline snippet, and rule
        authors should not have to know which. Request URLs are additionally
        included under ``javascript`` for script hosts (e.g.
        ``connect.facebook.net``) that appear as network fetches rather than
        as ``<script src>`` attributes.
        """
        return {
            "javascript": [*self.script_urls, *self.inline_scripts, *self.request_urls],
            "network": list(self.request_urls),
            "cookie": list(self.cookie_names),
            "html": [self.html] if self.html else [],
            "header": [f"{name}: {value}" for name, value in self.response_headers.items()],
        }

    def is_empty(self) -> bool:
        """True when the page yielded nothing usable to analyze."""
        return not any(
            (
                self.html,
                self.script_urls,
                self.inline_scripts,
                self.request_urls,
                self.cookie_names,
                self.response_headers,
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanOutcome:
    """Result of attempting to scan one website.

    A failed scan is a recorded outcome, not an exception that propagates.
    docs/SYSTEM_ARCHITECTURE.md Section 18 requires that one website's
    failure never halts the run: "Website A Failed -> Continue Scanning ->
    Save Error -> Notify User".
    """

    domain: str
    status: str
    artifacts: Optional[ScanArtifacts] = None
    error_message: Optional[str] = None
    duration_ms: Optional[int] = None

    @property
    def succeeded(self) -> bool:
        return self.status == STATUS_COMPLETED

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "status": self.status,
            "error_message": self.error_message,
            "duration_ms": self.duration_ms,
        }
