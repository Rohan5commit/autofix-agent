"""Datadog source adapter — validates and parses Datadog webhook payloads.

Expected payload shape (configure your Datadog webhook "Use custom payload"
option to emit this JSON template)::

    {
      "event_id": "abc123",
      "event_type": "error_tracking",            // or "monitor_alert"
      "title": "TypeError in checkout.charge",
      "message": "Cannot read property 'amount' of undefined",
      "link": "https://app.datadoghq.com/apm/error-tracking/issue/abc123",
      "priority": "P1",                           // P1..P5
      "alert_transition": "Triggered",            // Triggered | Re-Triggered | Recovered
      "error": {
        "type": "TypeError",
        "message": "Cannot read property 'amount' of undefined",
        "stack": "TypeError ... at charge (src/checkout.ts:42)",
        "function": "charge",
        "file": "src/checkout.ts",
        "line": 42
      },
      "tags": ["env:prod", "service:checkout"]
    }

Authentication: set ``DATADOG_WEBHOOK_SECRET`` and include it as the
``X-Autofix-Secret`` header from Datadog's "Custom Headers" option. Missing
env var → dev-mode, request accepted without a secret.
"""

from __future__ import annotations

import hmac
import logging
import os
from typing import ClassVar

from ..base import NormalizedIssue

logger = logging.getLogger(__name__)

_TRIGGERING_TRANSITIONS: frozenset[str] = frozenset({"Triggered", "Re-Triggered"})
_HIGH_PRIORITY: frozenset[str] = frozenset({"P1", "P2"})

# Datadog P-levels → our normalized severity
_PRIORITY_TO_SEVERITY: dict[str, str] = {
    "P1": "fatal",
    "P2": "error",
    "P3": "warning",
    "P4": "info",
    "P5": "info",
}

_SECRET_HEADER = "x-autofix-secret"


class DatadogAdapter:
    """Adapter for Datadog webhooks (Monitor alerts + Error Tracking)."""

    name: ClassVar[str] = "datadog"

    # ------------------------------------------------------------------ verify
    def verify(self, body: bytes, headers: dict[str, str]) -> bool:
        """Shared-secret auth via ``X-Autofix-Secret`` header.

        If ``DATADOG_WEBHOOK_SECRET`` is unset, verification is skipped.
        """
        secret = os.environ.get("DATADOG_WEBHOOK_SECRET")
        if not secret:
            logger.warning(
                "DATADOG_WEBHOOK_SECRET not set — skipping Datadog auth check"
            )
            return True

        received = _header(headers, _SECRET_HEADER)
        if not received:
            return False
        return hmac.compare_digest(secret, received)

    # ---------------------------------------------------------- should_process
    def should_process(self, payload: dict) -> tuple[bool, str]:
        """Process only triggered, high-priority alerts."""
        transition = payload.get("alert_transition", "")
        if transition and transition not in _TRIGGERING_TRANSITIONS:
            return False, f"alert_transition={transition!r} (want Triggered)"

        priority = payload.get("priority", "")
        if priority and priority not in _HIGH_PRIORITY:
            return False, f"priority={priority!r} (want P1 or P2)"

        if not payload.get("title") and not payload.get("event_id"):
            return False, "payload has neither title nor event_id"

        return True, ""

    # ------------------------------------------------------------------- parse
    def parse(self, payload: dict) -> NormalizedIssue:
        err = payload.get("error", {}) or {}
        priority = payload.get("priority", "")
        tags = payload.get("tags", []) or []

        return NormalizedIssue(
            source=self.name,
            external_id=str(payload.get("event_id", "")),
            permalink=payload.get("link", ""),
            title=payload.get("title") or "Datadog alert",
            error_type=err.get("type", ""),
            error_value=err.get("message") or payload.get("message", ""),
            error_function=err.get("function", ""),
            culprit=err.get("function", ""),
            filename=err.get("file", ""),
            line_number=_coerce_int(err.get("line")),
            stacktrace=err.get("stack", ""),
            severity=_PRIORITY_TO_SEVERITY.get(priority, "error"),
            platform=_platform_from_tags(tags),
            occurred_at=payload.get("date_happened") or payload.get("last_updated", ""),
            raw_context={
                "tags": tags,
                "event_type": payload.get("event_type", ""),
                "alert_transition": payload.get("alert_transition", ""),
                "priority": priority,
            },
        )

    # ------------------------------------------------------------------ detect
    def detect(self, payload: dict) -> bool:
        """Datadog payloads have a flat shape with ``alert_transition`` or
        ``event_type`` at the top level (never nested under ``data.event``)."""
        if "data" in payload and isinstance(payload.get("data"), dict):
            # looks more like Sentry — let SentryAdapter.detect claim it
            return False
        return "alert_transition" in payload or "event_type" in payload


# ===========================================================================
# Helpers
# ===========================================================================


def _header(headers: dict[str, str], name: str) -> str | None:
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _coerce_int(value: object) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _platform_from_tags(tags: list[str]) -> str:
    """Extract a ``runtime:<x>`` or ``language:<x>`` value from Datadog tags."""
    for tag in tags:
        if not isinstance(tag, str):
            continue
        if tag.startswith("runtime:"):
            return tag.split(":", 1)[1]
        if tag.startswith("language:"):
            return tag.split(":", 1)[1]
    return ""
