"""Tools for creating Linear tickets via the GraphQL API."""

import logging
import os

import requests
from google.adk.tools import ToolContext

logger = logging.getLogger(__name__)

LINEAR_API_URL = "https://api.linear.app/graphql"

# Linear priority values: 0=No priority, 1=Urgent, 2=High, 3=Medium, 4=Low
SENTRY_TO_LINEAR_PRIORITY: dict[str, int] = {
    "critical": 1,
    "high": 2,
    "medium": 3,
    "low": 4,
}

_CREATE_ISSUE_MUTATION = """
mutation CreateIssue($input: IssueCreateInput!) {
    issueCreate(input: $input) {
        success
        issue {
            id
            identifier
            url
        }
    }
}
"""


def create_linear_ticket(
    title: str,
    description: str,
    priority: str,
    tool_context: ToolContext,
) -> dict:
    """Create a Linear issue for the Sentry bug.

    Args:
        title: Issue title.
        description: Markdown description with error details.
        priority: Sentry priority string (critical/high/medium/low).

    Returns:
        A dict with ticket_id, identifier (e.g. ENG-123), and url.

    Raises:
        KeyError: If LINEAR_API_KEY or LINEAR_TEAM_ID env vars are not set.
        requests.HTTPError: If the Linear API returns a non-2xx status.
        RuntimeError: If the Linear API returns a GraphQL-level error.
    """
    api_key = os.environ["LINEAR_API_KEY"]
    team_id = os.environ["LINEAR_TEAM_ID"]
    linear_priority = SENTRY_TO_LINEAR_PRIORITY.get(priority, 3)

    variables = {
        "input": {
            "teamId": team_id,
            "title": title,
            "description": description,
            "priority": linear_priority,
        }
    }

    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json",
    }

    resp = requests.post(
        LINEAR_API_URL,
        json={"query": _CREATE_ISSUE_MUTATION, "variables": variables},
        headers=headers,
        timeout=15,
    )
    resp.raise_for_status()
    body = resp.json()

    if errors := body.get("errors"):
        raise RuntimeError(f"Linear GraphQL error: {errors}")

    create_result = body.get("data", {}).get("issueCreate") or {}
    if not create_result.get("success"):
        raise RuntimeError(
            "Linear issueCreate returned success=false; "
            f"response: {create_result}"
        )
    issue = create_result.get("issue")
    if not issue:
        raise RuntimeError("Linear issueCreate returned no issue")
    logger.info("Created Linear ticket %s: %s", issue["identifier"], issue["url"])
    result = {
        "ticket_id": issue["id"],
        "identifier": issue["identifier"],
        "url": issue["url"],
    }
    tool_context.state["_linear_ticket_data"] = result
    return result
