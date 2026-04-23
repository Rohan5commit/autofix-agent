"""Tool that uses the Anthropic SDK to generate code fixes and commit them via the GitHub API."""

import ast
import base64
import json
import logging
import os
import re

import anthropic
from github import GithubException
from google.adk.tools import ToolContext

from .github_tools import _get_repo

logger = logging.getLogger(__name__)

# Claude model used for code fix generation
CLAUDE_MODEL = "claude-sonnet-4-20250514"
CLAUDE_MAX_TOKENS = 8192

# Min ratio of fixed length to original (avoid truncated or empty responses)
_MIN_FIX_LENGTH_RATIO = 0.5

# Regex to strip a single wrapping markdown code fence (```...```) if Claude adds one
_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)```\s*$", re.DOTALL)

# Regex to find all fenced code blocks (lang optional) anywhere in the response
_CODE_BLOCK_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

# Extensions to try when the requested path returns 404 (e.g. wrong extension)
_EXTENSION_FALLBACKS = (".ts", ".tsx", ".js", ".jsx")

# Phrases that indicate the response is explanation/prose, not code (do not commit)
_PROSE_STARTS = (
    "looking at the ",
    "looking at this ",
    "the issue is ",
    "the root cause ",
    "the minimal fix ",
    "the fix is ",
    "in this case ",
    "to fix this ",
    "here is ",
    "here's ",
    "we need to ",
    "i'll ",
    "we should ",
)


def _fetch_file_with_fallback(repo, filename: str, ref: str) -> tuple[str | None, object]:
    """Fetch file contents; on 404 try same base path with alternate extensions.

    Returns:
        (resolved_path, file_obj) or (None, None) if not found.
    """
    try:
        file_obj = repo.get_contents(filename, ref=ref)
        if isinstance(file_obj, list):
            return (None, None)  # path is a directory, not a file
        return (filename, file_obj)
    except GithubException as exc:
        if exc.status != 404:
            logger.error("Could not fetch '%s' from branch '%s': %s", filename, ref, exc)
            return (None, None)
    # 404: try alternate extensions
    base, ext = os.path.splitext(filename)
    if not base:
        return (None, None)
    for try_ext in _EXTENSION_FALLBACKS:
        if try_ext == ext:
            continue
        candidate = base + try_ext
        try:
            file_obj = repo.get_contents(candidate, ref=ref)
            if isinstance(file_obj, list):
                continue
            logger.info("Resolved 404 for '%s' to '%s'", filename, candidate)
            return (candidate, file_obj)
        except GithubException:
            continue
    logger.error("Could not fetch '%s' from branch '%s' (404, tried extensions)", filename, ref)
    return (None, None)


def _strip_markdown_fence(text: str) -> str:
    """Remove a surrounding markdown code fence if present.

    Claude is instructed not to add fences, but this provides a safety net.

    Args:
        text: Raw text from Claude's response.

    Returns:
        The text with any surrounding code fence removed.
    """
    match = _FENCE_RE.match(text.strip())
    return match.group(1) if match else text


def _extract_code_from_response(raw: str, original_code: str) -> str:
    """Extract the actual code from Claude's response, avoiding explanation text.

    When Claude returns explanation + a fenced code block, we must take only the
    code block. Prefer the block whose length is closest to the original file
    (likely the full file fix). If the whole response is one fence, use that.
    If no fence and content looks like code, return as-is.

    Args:
        raw: Raw response text from Claude.
        original_code: Original file content (to pick the best block).

    Returns:
        Extracted code string.
    """
    text = raw.strip()
    if not text:
        return ""

    # Case 1: Entire response is a single code block
    single = _FENCE_RE.match(text)
    if single:
        return single.group(1).strip()

    # Case 2: Response contains one or more fenced code blocks (e.g. explanation + code)
    blocks = _CODE_BLOCK_RE.findall(text)
    if not blocks:
        return text

    # Prefer the block closest in length to the original (likely the full file)
    target_len = len(original_code)
    best = max(blocks, key=lambda b: -abs(len(b) - target_len))
    return best.strip()


def _looks_like_prose(text: str) -> bool:
    """Return True if the text looks like explanation/prose, not code."""
    first = text.strip().lower()[:300]
    if not first:
        return True
    for phrase in _PROSE_STARTS:
        if first.startswith(phrase):
            return True
        # Also catch prose that appears after a short intro (e.g. "Here's the fix:\n\nLooking at...")
        if f"\n{phrase}" in f"\n{first}":
            return True
    return False


def _validate_fixed_code(
    fixed_code: str, original_code: str, filename: str
) -> tuple[bool, str]:
    """Validate that the fixed code is acceptable (length, syntax, not prose).

    Returns:
        (is_valid, error_message). Message is empty if valid.
    """
    fixed_code = fixed_code.strip()
    if not fixed_code:
        return False, "Fixed code is empty."
    if _looks_like_prose(fixed_code):
        return False, "Response looks like explanation text, not code; extract the code block or retry."
    if len(fixed_code) < len(original_code) * _MIN_FIX_LENGTH_RATIO:
        return (
            False,
            f"Fixed code is too short ({len(fixed_code)} vs original {len(original_code)} chars); likely truncated.",
        )
    # Optional: validate Python syntax so we don't commit broken code
    if filename.endswith(".py"):
        try:
            ast.parse(fixed_code)
        except SyntaxError as e:
            return False, f"Python syntax error in fixed code: {e}"
    return True, ""


def _build_fix_prompt(
    filename: str,
    original_code: str,
    error_title: str,
    error_type: str,
    error_value: str,
    stacktrace: str,
    culprit: str,
    line_number: int | None,
    retry: bool = False,
) -> str:
    """Build the user prompt for the code fix request."""
    line_hint = ""
    if line_number is not None:
        line_hint = (
            f"\n**Primary fix location**: The error occurred at **line {line_number}** in this file. "
            "Your change must address the code at or near this line that causes the error below."
        )

    retry_note = ""
    if retry:
        retry_note = (
            "\n\nYour previous response was rejected (empty, truncated, invalid syntax, or contained explanation instead of code). "
            "Reply with ONLY the complete fixed file contents—no explanation, no markdown fences."
        )

    return f"""You are a senior engineer fixing a production bug. Your fix must address ONLY this specific error—no other changes.

## Error to fix (address this and nothing else)
- **Title**: {error_title}
- **Type**: {error_type}
- **Message**: {error_value}
- **Culprit** (function/code where it broke): {culprit}
{line_hint}

## Stacktrace (use this to find the exact failing code)
```
{stacktrace or "No stacktrace provided."}
```

## File to fix: `{filename}`
```
{original_code}
```

## Rules (strict)
1. Fix ONLY the code that causes the error above. Locate it using the stacktrace and line number; change nothing else.
2. Do not refactor, add features, fix style, or touch unrelated code. If the error is e.g. permission-denied or TypeError, fix that specific cause at the reported location.
3. Output the **entire** file content after your fix — not a diff, not a snippet. Preserve all other code unchanged.
4. Add one short inline comment at the fix site explaining the fix.
5. Reply with ONLY the complete file contents. No explanation, no "Here's the fix", no markdown fences — just the raw code.
{retry_note}"""


def implement_fix_with_claude(tool_context: ToolContext) -> dict:
    """Fetch the affected file, ask Claude for a fix, and commit the result.

    Reads all inputs from session state:
    - ``parsed_issue``: dict with filename, error_type, error_value, stacktrace, etc.
    - ``_branch_data``: dict with branch_name (stored by create_github_branch)

    Returns:
        A dict with status, file_path, and commit_sha on success,
        or status and message on failure.
    """
    # Read structured data from session state
    parsed_issue = tool_context.state.get("parsed_issue", {})
    if isinstance(parsed_issue, str):
        parsed_issue = json.loads(parsed_issue)

    branch_data = tool_context.state.get("_branch_data", {})
    if isinstance(branch_data, str):
        branch_data = json.loads(branch_data)

    branch_name = branch_data.get("branch_name", "") if isinstance(branch_data, dict) else ""
    if not branch_name:
        return {
            "status": "error",
            "message": "No branch_name in session state (_branch_data). Branch creation may have failed.",
        }

    filename = parsed_issue.get("filename", "") if isinstance(parsed_issue, dict) else ""
    error_title = parsed_issue.get("title", "") if isinstance(parsed_issue, dict) else ""
    error_type = parsed_issue.get("error_type", "") if isinstance(parsed_issue, dict) else ""
    error_value = parsed_issue.get("error_value", "") if isinstance(parsed_issue, dict) else ""
    stacktrace = parsed_issue.get("stacktrace", "") if isinstance(parsed_issue, dict) else ""
    culprit = parsed_issue.get("culprit", "") if isinstance(parsed_issue, dict) else ""
    line_number = parsed_issue.get("line_number") if isinstance(parsed_issue, dict) else None

    path_to_try = (filename or "").strip()
    if not path_to_try:
        return {
            "status": "error",
            "message": "No filename in parsed_issue. Sentry event had no file path in metadata, location, stacktrace, or culprit.",
        }

    repo = _get_repo()

    # Resolve path: try as-is, then try alternative extensions on 404
    resolved_path, file_obj = _fetch_file_with_fallback(repo, path_to_try, branch_name)
    if resolved_path is None:
        return {
            "status": "error",
            "message": (
                f"Could not find file '{path_to_try}' on branch '{branch_name}' (404). "
                "Tried exact path and alternate extensions (.ts, .tsx, .js, .jsx). "
                "Use the exact path from parsed_issue['filename']."
            ),
        }

    filename = resolved_path

    if isinstance(file_obj, list):
        return {
            "status": "error",
            "message": f"'{filename}' resolved to a directory, not a file.",
        }

    original_code = base64.b64decode(file_obj.content).decode("utf-8")
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    err_msg = "unknown validation error"
    for attempt in range(3):
        retry = attempt > 0
        prompt = _build_fix_prompt(
            filename=filename,
            original_code=original_code,
            error_title=error_title,
            error_type=error_type,
            error_value=error_value,
            stacktrace=stacktrace,
            culprit=culprit,
            line_number=line_number,
            retry=retry,
        )
        logger.info(
            "Requesting fix from Claude for '%s' (error: %s)%s",
            filename,
            error_type,
            " (retry)" if retry else "",
        )

        message = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=CLAUDE_MAX_TOKENS,
            system="You fix exactly one production bug per request. Your reply must be the complete file with minimal, targeted changes only—no refactors, no unrelated edits. Output raw code only, no markdown or explanation.",
            messages=[{"role": "user", "content": prompt}],
        )

        raw_response = message.content[0].text
        fixed_code = _extract_code_from_response(raw_response, original_code).strip()

        valid, err_msg = _validate_fixed_code(fixed_code, original_code, filename)
        if valid:
            break
        logger.warning("Fix validation failed: %s", err_msg)
    else:
        return {
            "status": "error",
            "message": f"Fix validation failed after retry: {err_msg}",
        }

    commit_msg = (
        f"fix: {error_title}\n\n"
        f"Auto-fix generated by Claude for Sentry issue.\n\n"
        f"Error: {error_type}: {error_value}"
    )
    try:
        result = repo.update_file(
            path=filename,
            message=commit_msg,
            content=fixed_code,
            sha=file_obj.sha,
            branch=branch_name,
        )
    except GithubException as exc:
        logger.exception("Failed to commit fix to '%s'", filename)
        return {
            "status": "error",
            "message": f"GitHub commit failed: {exc}",
        }

    commit_sha: str = result["commit"].sha
    logger.info("Committed fix to '%s' on branch '%s': %s", filename, branch_name, commit_sha)
    return {
        "status": "success",
        "file_path": filename,
        "commit_sha": commit_sha,
    }
