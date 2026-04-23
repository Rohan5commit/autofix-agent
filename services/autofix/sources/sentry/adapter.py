"""Sentry source adapter — verifies webhooks, filters, and parses payloads."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from typing import ClassVar

import requests

from ..base import NormalizedIssue
from .schemas import SentryWebhookPayload

logger = logging.getLogger(__name__)

_ALLOWED_LEVELS: frozenset[str] = frozenset({"error", "fatal"})
_SENTRY_LATEST_EVENT_URL = "https://sentry.io/api/0/issues/{issue_id}/events/latest/"
_SIGNATURE_HEADER = "sentry-hook-signature"


class SentryAdapter:
    """Adapter for Sentry Integration webhooks (Issue Alerts)."""

    name: ClassVar[str] = "sentry"

    # ------------------------------------------------------------------ verify
    def verify(self, body: bytes, headers: dict[str, str]) -> bool:
        """Verify the HMAC-SHA256 signature sent in ``sentry-hook-signature``.

        If ``SENTRY_CLIENT_SECRET`` is not set, signature checking is skipped
        (dev-friendly).
        """
        secret = os.environ.get("SENTRY_CLIENT_SECRET")
        if not secret:
            logger.warning(
                "SENTRY_CLIENT_SECRET not set — skipping signature verification"
            )
            return True

        # header lookup is case-insensitive for HTTP — normalise
        sig = _header(headers, _SIGNATURE_HEADER)
        if not sig:
            return False

        expected = hmac.new(
            key=secret.encode("utf-8"),
            msg=body,
            digestmod=hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig)

    # ---------------------------------------------------------- should_process
    def should_process(self, payload: dict) -> tuple[bool, str]:
        """Process only newly created error/fatal events."""
        parsed = SentryWebhookPayload(**payload)

        if parsed.action != "created":
            return False, f"action={parsed.action!r} (want 'created')"

        event = parsed.data.event
        if event is None:
            return False, "no event data present"

        if event.level not in _ALLOWED_LEVELS:
            return False, (
                f"level={event.level!r} (want one of {sorted(_ALLOWED_LEVELS)})"
            )

        return True, ""

    # ------------------------------------------------------------------- parse
    def parse(self, payload: dict) -> NormalizedIssue:
        """Convert a Sentry webhook payload into a NormalizedIssue.

        Falls back to the Sentry REST API for stacktrace/line info when the
        webhook payload lacks it (requires ``SENTRY_AUTH_TOKEN``).
        """
        event_data = payload.get("data", {}).get("event", {}) or {}

        issue_id = str(event_data.get("issue_id", ""))
        title = event_data.get("title", "Unknown error")
        culprit = event_data.get("culprit", "")
        level = event_data.get("level", "error")
        permalink = event_data.get("web_url", "")
        platform = event_data.get("platform", "")
        occurred_at = event_data.get("datetime", "")
        location = event_data.get("location", "")

        metadata = event_data.get("metadata", {}) or {}
        error_type = metadata.get("type", "")
        error_value = metadata.get("value", "")
        error_function = metadata.get("function", "")
        filename = metadata.get("filename", "") or location

        stacktrace, line_number, stack_filename = _extract_stacktrace_from_event(event_data)

        if not stacktrace:
            token = os.environ.get("SENTRY_AUTH_TOKEN")
            if token and issue_id:
                f_st, f_ln, f_fn = _fetch_stacktrace(token, issue_id)
                if f_st:
                    stacktrace, line_number = f_st, f_ln
                    if f_fn:
                        stack_filename = f_fn

        # Prefer in-app stack frame path (canonical repo path)
        if stack_filename:
            filename = stack_filename
        if not filename and location:
            filename = location
        if not filename and culprit:
            filename = _filename_from_culprit(culprit)

        issue = NormalizedIssue(
            source=self.name,
            external_id=issue_id,
            permalink=permalink,
            title=title,
            error_type=error_type,
            error_value=error_value,
            error_function=error_function,
            culprit=culprit,
            filename=filename,
            line_number=line_number,
            stacktrace=stacktrace,
            severity=level,
            platform=platform,
            occurred_at=occurred_at,
            raw_context={"sentry_location": location},
        )
        logger.info(
            "Parsed Sentry issue %s: %s (severity=%s)",
            issue_id,
            title,
            level,
        )
        return issue

    # ------------------------------------------------------------------ detect
    def detect(self, payload: dict) -> bool:
        """A Sentry webhook body always nests the event under ``data.event``."""
        data = payload.get("data")
        return isinstance(data, dict) and "event" in data


# ===========================================================================
# Helpers (previously in agents/.../tools/sentry_tools.py)
# ===========================================================================


def _header(headers: dict[str, str], name: str) -> str | None:
    """Case-insensitive header lookup."""
    lname = name.lower()
    for k, v in headers.items():
        if k.lower() == lname:
            return v
    return None


def _filename_from_culprit(culprit: str) -> str:
    """Derive a file path from culprit like ``getGames(src/Models/Games)``.

    Best-effort for React Native / TS — appends ``.ts`` when no extension.
    """
    if not culprit or "(" not in culprit or ")" not in culprit:
        return ""
    match = re.search(r"\(([^)]+)\)", culprit)
    if not match:
        return ""
    path = match.group(1).strip()
    if not path or not re.match(r"^[\w./\\-]+$", path):
        return ""
    if re.search(r"\.[a-zA-Z0-9]+$", path):
        return path
    return path + ".ts"


def _extract_stacktrace_from_event(event_data: dict) -> tuple[str, int | None, str]:
    """Return ``(stacktrace_string, first_in_app_lineno, first_in_app_filename)``."""
    exception = event_data.get("exception", {}) or {}
    frames: list[str] = []
    first_in_app_line: int | None = None
    first_in_app_filename: str = ""

    for exc_value in exception.get("values", []) or []:
        st = exc_value.get("stacktrace", {}) or {}
        for frame in st.get("frames", []) or []:
            raw_path = frame.get("filename") or frame.get("abs_path", "?")
            filename = raw_path if raw_path != "?" else "?"
            lineno = frame.get("lineno", "?")
            func = frame.get("function", "?")
            context_line = (frame.get("context_line") or "").strip()
            in_app = frame.get("in_app", False)

            if in_app:
                if first_in_app_line is None and isinstance(lineno, int):
                    first_in_app_line = lineno
                if (
                    not first_in_app_filename
                    and filename
                    and filename != "?"
                    and not filename.startswith("app://")
                    and filename != "native"
                ):
                    first_in_app_filename = filename

            marker = " *" if in_app else ""
            frames.append(f'  File "{raw_path}", line {lineno}, in {func}{marker}')
            if context_line:
                frames.append(f"    {context_line}")

    stacktrace_str = "\n".join(frames) if frames else ""
    return stacktrace_str, first_in_app_line, first_in_app_filename


def _fetch_stacktrace(token: str, issue_id: str) -> tuple[str, int | None, str]:
    """Fetch the latest event's stacktrace from the Sentry REST API."""
    url = _SENTRY_LATEST_EVENT_URL.format(issue_id=issue_id)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        event = resp.json()
    except requests.RequestException as exc:
        logger.warning(
            "Failed to fetch Sentry stacktrace for issue %s: %s", issue_id, exc
        )
        return "", None, ""
    return _extract_stacktrace_from_event(event)
