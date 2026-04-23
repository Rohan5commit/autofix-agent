"""Core types for the pluggable source adapter system.

A source adapter converts a vendor-specific webhook payload (Sentry, Datadog,
Rollbar, logs...) into a ``NormalizedIssue`` that the autofix pipeline
(Linear ticket → GitHub branch → Claude fix → PR) consumes.

To add a new source:

1. Create ``sources/<name>/adapter.py`` with a class implementing ``SourceAdapter``.
2. Register it in ``sources/<name>/__init__.py`` via ``register(Adapter)``.
3. Import the package in ``sources/__init__.py`` so registration runs at import time.
"""

from typing import ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class NormalizedIssue(BaseModel):
    """Source-agnostic representation of an error the pipeline should fix.

    All downstream tools (Linear, GitHub branch, Claude fix, PR) read from this
    shape. Adapters must populate at least: source, external_id, title.

    ``raw_context`` is an escape hatch — put source-specific signal there if
    Claude's fix prompt benefits from it (e.g. Datadog APM spans, Sentry tags).
    """

    # Identity
    source: str                              # "sentry", "datadog", ...
    external_id: str                         # source-side issue/event id
    permalink: str = ""                      # link back to source UI

    # What Linear + Claude consume
    title: str
    error_type: str = ""
    error_value: str = ""
    error_function: str = ""
    culprit: str = ""
    filename: str = ""
    line_number: int | None = None
    stacktrace: str = ""

    # Routing + context
    severity: str = "error"                  # fatal | error | warning | info
    platform: str = ""
    occurred_at: str = ""

    # Source-specific extras for prompting / provenance
    raw_context: dict = Field(default_factory=dict)

    def to_state_dict(self) -> dict:
        """Dump to a dict stored in ADK session state under key ``parsed_issue``.

        Backward-compat aliases (``issue_id``, ``url``, ``level``, ``datetime``)
        are added so tools written against the pre-refactor field names keep
        working unchanged.
        """
        data = self.model_dump()
        data["issue_id"] = self.external_id
        data["url"] = self.permalink
        data["level"] = self.severity
        data["datetime"] = self.occurred_at
        # pre-refactor code expected a flat key called "location"; derive it
        data["location"] = self.filename
        return data


@runtime_checkable
class SourceAdapter(Protocol):
    """Protocol every source adapter implements.

    ``name`` is the URL slug — requests land on ``POST /webhooks/<name>``.
    """

    name: ClassVar[str]

    def verify(self, body: bytes, headers: dict[str, str]) -> bool:
        """Authenticate the request. Return False → server responds 401.

        Implementations may return True when no secret is configured (dev-mode),
        mirroring today's Sentry behaviour.
        """
        ...

    def should_process(self, payload: dict) -> tuple[bool, str]:
        """Decide whether this payload should trigger the pipeline.

        Returns ``(True, "")`` to proceed, or ``(False, reason)`` to respond 200
        with ``{"status": "ignored", "reason": <reason>}``.
        """
        ...

    def parse(self, payload: dict) -> NormalizedIssue:
        """Convert the raw payload into a NormalizedIssue."""
        ...

    def detect(self, payload: dict) -> bool:
        """Heuristic: does this payload look like one of ours?

        Used by the ADK web UI flow where a user pastes raw JSON and the
        registry must guess which adapter should parse it.
        """
        ...
