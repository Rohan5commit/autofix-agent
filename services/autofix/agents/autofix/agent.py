"""ADK agent definition: SequentialAgent with 5 sub-agents for the Autofix pipeline.

Source-agnostic — issue data in ``parsed_issue`` is populated by a
``SourceAdapter`` (Sentry, Datadog, …) before the pipeline runs.
"""

from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.models.anthropic_llm import AnthropicLlm

from .tools.claude_tools import implement_fix_with_claude
from .tools.github_tools import create_github_branch, open_pull_request
from .tools.issue_tools import ensure_parsed_issue
from .tools.linear_tools import create_linear_ticket

# Haiku for orchestration (tool-calling only — cheap and fast)
_ORCHESTRATION_MODEL = AnthropicLlm(model="claude-haiku-4-5-20251001")

# Sonnet for agents that compose meaningful text (ticket descriptions, PR bodies)
_COMPOSING_MODEL = AnthropicLlm(model="claude-sonnet-4-20250514")

# ---------------------------------------------------------------------------
# Sub-agent 1: Ensure Parsed Issue
# ---------------------------------------------------------------------------

issue_parser = LlmAgent(
    name="issue_parser",
    model=_ORCHESTRATION_MODEL,
    instruction="""You ensure an issue is parsed and available in session state.

Call `ensure_parsed_issue` with no arguments. It handles three cases automatically:
- If `parsed_issue` is already in state (webhook flow): returns it immediately.
- If `raw_payload` is in state (ADK web UI): detects the source and parses.
- Otherwise tries to parse JSON from the user's message.

You MUST call the tool exactly once. Return the result as-is.""",
    tools=[ensure_parsed_issue],
    output_key="parsed_issue_summary",
)

# ---------------------------------------------------------------------------
# Sub-agent 2: Create Linear Ticket
# ---------------------------------------------------------------------------

linear_creator = LlmAgent(
    name="linear_creator",
    model=_COMPOSING_MODEL,
    instruction="""You create Linear tickets for bugs. Read from session state:
- 'parsed_issue': source, external_id, title, error_type, error_value, error_function, culprit, filename, line_number, permalink (link back to the source tool — Sentry, Datadog, etc.), stacktrace, severity
- 'github_repo': optional, e.g. "owner/repo"
- 'github_default_branch': optional, e.g. "main"

Compose a human-readable ticket:

**Title**: "[Bug] <short error summary> in <function>"
- Derive the short summary from `error_value`, NOT `error_type` (which is often just "Error").
- If error_value contains a bracketed code like `[firestore/permission-denied]`, use that as the summary (e.g. "Firestore permission denied").
- Include the function name from `error_function` (or from culprit).
- Examples:
  - "[Bug] Firestore permission denied in getGames"
  - "[Bug] TypeError: Cannot read property of undefined in fetchUser"
  - "[Bug] Unhandled promise rejection in parseConfig"

**Description** (markdown, in this order; include every section):
1. **Summary** (1–2 sentences): What broke and where, in plain language.
2. **Code location**: Link to the code (use github_repo + filename + line_number if available), or "File: <filename>" and "Line: <line_number>".
3. **Source**: You MUST include a link back to the originating monitoring tool. Use `parsed_issue['permalink']` and label it with `parsed_issue['source']` (e.g. "Sentry: <url>", "Datadog: <url>"). This is required.
4. **Stack trace** (for engineers): Full stacktrace in a fenced code block.

Keep the description scannable: summary and links first, raw stack last.

For priority, pass one of: critical, high, medium, low. Map from `parsed_issue['severity']`:
- fatal → critical
- error → high
- warning → medium
- info → low

Call `create_linear_ticket` with title, description, and priority. Return the ticket info (identifier and url).""",
    tools=[create_linear_ticket],
    output_key="linear_ticket",
)

# ---------------------------------------------------------------------------
# Sub-agent 3: Create GitHub Branch
# ---------------------------------------------------------------------------

branch_creator = LlmAgent(
    name="branch_creator",
    model=_ORCHESTRATION_MODEL,
    instruction="""You create GitHub branches for bug fixes.

Call `create_github_branch` with no arguments — it reads Linear ticket data and parsed issue from session state to build a descriptive branch name automatically.

You MUST call the tool exactly once. Return the branch info as-is.""",
    tools=[create_github_branch],
    output_key="branch_info",
)

# ---------------------------------------------------------------------------
# Sub-agent 4: Implement Fix with Claude
# ---------------------------------------------------------------------------

code_fixer = LlmAgent(
    name="code_fixer",
    model=_ORCHESTRATION_MODEL,
    instruction="""You coordinate code fixes using Claude.

Call `implement_fix_with_claude` with no arguments — it reads parsed_issue and branch data from session state automatically.

You MUST call the tool exactly once. Do not ask for more information. Return the tool result as-is.""",
    tools=[implement_fix_with_claude],
    output_key="fix_result",
)

# ---------------------------------------------------------------------------
# Sub-agent 5: Open Pull Request
# ---------------------------------------------------------------------------

pr_creator = LlmAgent(
    name="pr_creator",
    model=_COMPOSING_MODEL,
    instruction="""You open pull requests for bug fixes. Read from session state:
- 'parsed_issue': error info, `permalink` (link back to source — Sentry, Datadog, etc.), and `source` (string: which tool reported the error)
- '_linear_ticket_data': identifier and url (structured dict)
- 'fix_result': commit info (may be success or error)

The tool reads branch_name from state automatically. You provide title and body only.

Call `open_pull_request` with:
- title: "fix: <error_title>" from parsed_issue['title']
- body (markdown): summary, source link labelled with `parsed_issue['source']` (e.g. "Sentry: <permalink>"), Linear link (_linear_ticket_data['url']), and what was changed from fix_result (or note if fix step failed)

You MUST call the tool exactly once. Do not ask for more information.""",
    tools=[open_pull_request],
    output_key="pr_result",
)

# ---------------------------------------------------------------------------
# Root SequentialAgent
# ---------------------------------------------------------------------------

root_agent = SequentialAgent(
    name="autofix_pipeline",
    sub_agents=[issue_parser, linear_creator, branch_creator, code_fixer, pr_creator],
    description=(
        "Source-agnostic bug fix pipeline: Parse (any source) → Linear ticket → "
        "Branch → Claude Fix → PR"
    ),
)
