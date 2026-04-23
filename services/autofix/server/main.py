"""FastAPI application with a pluggable ``/webhooks/{source}`` endpoint.

Sources are resolved via the ``sources`` registry — requests to
``/webhooks/sentry`` dispatch to ``SentryAdapter``, ``/webhooks/datadog`` to
``DatadogAdapter``, etc. Adding a new source means implementing
``SourceAdapter`` and registering it — no endpoint changes required.
"""

import json
import logging
import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Request, Response
from google.adk.runners import InMemoryRunner
from google.genai import types

import sources
from agents.autofix import root_agent

# Load environment from service root .env (no-op in Docker with env vars injected)
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Autofix", version="0.2.0")

_APP_NAME = "autofix"
_USER_ID = "autofix-webhook"

runner = InMemoryRunner(agent=root_agent, app_name=_APP_NAME)


async def run_pipeline(parsed_issue: dict, external_id: str) -> None:
    """Run the autofix pipeline as a background task.

    Creates a new ADK session with the normalized issue in state under
    ``parsed_issue`` (name kept for backward compat with tool code) and streams
    the agent until a final response is produced.

    Args:
        parsed_issue: ``NormalizedIssue.to_state_dict()`` output.
        external_id: Upstream issue ID, used for session naming and logging.
    """
    source = parsed_issue.get("source", "unknown")
    session_id = f"{source}-{external_id}-{uuid.uuid4().hex[:8]}"

    initial_state: dict = {
        "parsed_issue": parsed_issue,
    }
    if repo := os.environ.get("GITHUB_REPO"):
        initial_state["github_repo"] = repo
    if default_branch := os.environ.get("GITHUB_DEFAULT_BRANCH", "main"):
        initial_state["github_default_branch"] = default_branch

    await runner.session_service.create_session(
        app_name=_APP_NAME,
        user_id=_USER_ID,
        session_id=session_id,
        state=initial_state,
    )

    logger.info(
        "Starting pipeline for %s issue %s (session=%s)",
        source,
        external_id,
        session_id,
    )

    user_message = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    f"Process {source} issue {external_id}. "
                    "The parsed issue is already in session state under 'parsed_issue'. "
                    "Create the Linear ticket, then the branch, then implement the fix, then open the PR."
                )
            )
        ],
    )

    try:
        async for event in runner.run_async(
            user_id=_USER_ID,
            session_id=session_id,
            new_message=user_message,
        ):
            if event.is_final_response():
                output = (
                    event.content.parts[0].text
                    if event.content and event.content.parts
                    else "no output"
                )
                logger.info(
                    "Pipeline completed for %s issue %s: %s",
                    source,
                    external_id,
                    output,
                )
    except Exception:
        logger.exception(
            "Pipeline failed for %s issue %s (session=%s)",
            source,
            external_id,
            session_id,
        )


@app.post("/webhooks/{source}", status_code=202)
async def source_webhook(
    source: str,
    request: Request,
    background_tasks: BackgroundTasks,
) -> Response:
    """Generic webhook endpoint — dispatches to the adapter named ``source``.

    Returns:
        404 if ``source`` is not registered.
        401 if the adapter's signature/auth check fails.
        400 if the body is not valid JSON.
        200 ``{"status": "ignored", "reason": ...}`` if the payload does not meet criteria.
        202 if the pipeline was enqueued.
    """
    adapter = sources.get(source)
    if adapter is None:
        return Response(
            status_code=404,
            content=json.dumps(
                {"status": "unknown_source", "registered": sources.all_sources()}
            ),
            media_type="application/json",
        )

    body = await request.body()

    if not adapter.verify(body, dict(request.headers)):
        return Response(status_code=401, content="Invalid signature")

    try:
        payload_dict = json.loads(body)
    except json.JSONDecodeError as e:
        logger.warning("Invalid JSON in %s webhook body: %s", source, e)
        return Response(status_code=400, content="Invalid JSON")

    ok, reason = adapter.should_process(payload_dict)
    if not ok:
        logger.info("Ignoring %s webhook: %s", source, reason)
        return Response(
            status_code=200,
            content=json.dumps({"status": "ignored", "reason": reason}),
            media_type="application/json",
        )

    issue = adapter.parse(payload_dict)
    background_tasks.add_task(run_pipeline, issue.to_state_dict(), issue.external_id)
    return Response(
        status_code=202,
        content=f"Processing {source} issue {issue.external_id}",
    )


@app.get("/health")
async def health() -> dict:
    """Health check — returns registered sources too."""
    return {"status": "ok", "sources": sources.all_sources()}
