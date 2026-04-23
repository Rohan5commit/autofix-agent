"""Source-agnostic tool for ensuring a parsed issue is present in session state.

In the webhook flow ``server.main`` pre-populates state with ``parsed_issue``,
so this tool is a no-op. In the ADK web UI flow the user pastes raw JSON and
the tool uses the source registry to detect which adapter should parse it.
"""

from __future__ import annotations

import json
import logging

from google.adk.tools import ToolContext

import sources

logger = logging.getLogger(__name__)


def ensure_parsed_issue(tool_context: ToolContext) -> dict:
    """Ensure ``parsed_issue`` exists in session state, parsing if needed.

    Dispatch paths:
    1. **Webhook**: ``parsed_issue`` already populated → return as-is.
    2. **ADK web UI with a payload in state**: a ``raw_payload`` dict in state →
       detect its source and parse.
    3. **ADK web UI with JSON in the user message**: extract JSON from message
       text, detect its source, parse.

    Returns:
        The parsed issue dict, or ``{"error": ...}`` on failure.
    """
    existing = tool_context.state.get("parsed_issue")
    if isinstance(existing, dict) and existing.get("external_id"):
        logger.info(
            "parsed_issue already in state (source=%s, external_id=%s), skipping parse",
            existing.get("source", "?"),
            existing["external_id"],
        )
        return existing
    # legacy webhook state that used issue_id (pre-refactor) is still acceptable
    if isinstance(existing, dict) and existing.get("issue_id"):
        return existing

    raw_payload = tool_context.state.get("raw_payload") or tool_context.state.get(
        "sentry_payload"
    )
    if raw_payload:
        if isinstance(raw_payload, str):
            raw_payload = json.loads(raw_payload)
        return _parse_and_store(raw_payload, tool_context)

    user_content = tool_context.user_content
    if user_content and user_content.parts:
        for part in user_content.parts:
            text = getattr(part, "text", None)
            if not text:
                continue
            payload = _try_parse_json(text)
            if isinstance(payload, dict):
                return _parse_and_store(payload, tool_context)

    return {
        "error": (
            "No webhook payload found. Paste a Sentry or Datadog webhook JSON "
            "payload, or POST to /webhooks/<source> to process."
        )
    }


def _try_parse_json(text: str) -> dict | None:
    """Parse JSON directly, or from the first ``{`` onward."""
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except (json.JSONDecodeError, ValueError):
        pass
    brace_start = text.find("{")
    if brace_start < 0:
        return None
    try:
        obj = json.loads(text[brace_start:])
        return obj if isinstance(obj, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


def _parse_and_store(payload: dict, tool_context: ToolContext) -> dict:
    """Detect the source, parse, and write the result into session state."""
    adapter = sources.detect(payload)
    if adapter is None:
        return {
            "error": (
                "Could not detect source from payload shape. Registered sources: "
                f"{sources.all_sources()}."
            )
        }
    issue = adapter.parse(payload)
    state_dict = issue.to_state_dict()
    tool_context.state["raw_payload"] = payload
    tool_context.state["parsed_issue"] = state_dict
    logger.info(
        "Parsed %s issue %s via ADK-web dispatch",
        issue.source,
        issue.external_id,
    )
    return state_dict
