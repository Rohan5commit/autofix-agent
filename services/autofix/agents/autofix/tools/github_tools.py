"""Tools for GitHub branch creation and pull request management via PyGithub."""

import json
import logging
import os
import re
import time
from datetime import datetime, timezone

import jwt
import requests
from github import Github
from github.GithubException import GithubException
from github.Repository import Repository
from google.adk.tools import ToolContext

logger = logging.getLogger(__name__)

# Cache for GitHub App installation token (token, expires_at timestamp).
_installation_token_cache: tuple[str, float] | None = None


def _get_github_app_installation_token() -> str:
    """Obtain an installation access token using GitHub App credentials.

    Uses GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, and either
    GITHUB_APP_PRIVATE_KEY (PEM string) or GITHUB_APP_PRIVATE_KEY_PATH.

    Returns:
        Installation access token string.

    Raises:
        KeyError: If required App env vars are missing.
        requests.RequestException: If the token API request fails.
    """
    app_id = os.environ["GITHUB_APP_ID"]
    installation_id = os.environ["GITHUB_APP_INSTALLATION_ID"]
    key_str = os.environ.get("GITHUB_APP_PRIVATE_KEY")
    if not key_str:
        key_path = os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH")
        if not key_path:
            raise KeyError(
                "Set GITHUB_APP_PRIVATE_KEY (PEM string) or GITHUB_APP_PRIVATE_KEY_PATH"
            )
        with open(key_path, encoding="utf-8") as f:
            key_str = f.read()
    # In .env, newlines in the key are often stored as literal \n
    if "\\n" in key_str and "\n" not in key_str:
        key_str = key_str.replace("\\n", "\n")

    now = int(time.time())
    payload = {
        "iat": now - 60,
        "exp": now + 600,
        "iss": app_id,
    }
    encoded_jwt = jwt.encode(
        payload, key_str, algorithm="RS256"
    )
    if hasattr(encoded_jwt, "decode"):
        encoded_jwt = encoded_jwt.decode("utf-8")

    url = (
        f"https://api.github.com/app/installations/{installation_id}/access_tokens"
    )
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {encoded_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    token = data["token"]
    expires_at = data.get("expires_at")
    # Parse ISO8601 and cache; if missing, treat as 1 hour from now
    if expires_at:
        dt = datetime.fromisoformat(
            expires_at.replace("Z", "+00:00")
        )
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        exp_ts = dt.timestamp()
    else:
        exp_ts = time.time() + 3600
    global _installation_token_cache
    _installation_token_cache = (token, exp_ts)
    return token


def _get_github_token() -> str:
    """Return a GitHub token: from App installation or from GITHUB_TOKEN.

    If GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, and private key are set,
    uses GitHub App and caches the installation token until 5 minutes before
    expiry. Otherwise uses GITHUB_TOKEN (PAT or pre-generated app token).

    Returns:
        Token string for use with Github().

    Raises:
        KeyError: If neither App config nor GITHUB_TOKEN is set.
    """
    use_app = (
        os.environ.get("GITHUB_APP_ID")
        and os.environ.get("GITHUB_APP_INSTALLATION_ID")
        and (os.environ.get("GITHUB_APP_PRIVATE_KEY") or os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH"))
    )
    if use_app:
        global _installation_token_cache
        if _installation_token_cache is not None:
            token, expires_at = _installation_token_cache
            if time.time() < expires_at - 300:
                return token
        return _get_github_app_installation_token()
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise KeyError(
            "Set GITHUB_TOKEN or GitHub App env vars "
            "(GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_PATH)"
        )
    return token


def _get_repo() -> Repository:
    """Instantiate a PyGithub client and return the configured repository.

    Uses GitHub App installation token if App env vars are set, otherwise
    GITHUB_TOKEN. Reads GITHUB_REPO from environment.

    Returns:
        The PyGithub Repository object.

    Raises:
        KeyError: If token (or App config) or GITHUB_REPO env vars are not set.
    """
    token = _get_github_token()
    repo_name = os.environ["GITHUB_REPO"]
    return Github(token).get_repo(repo_name)


def _extract_error_code(error_value: str) -> str:
    """Extract a bracketed error code from error_value if present.

    e.g. "[firestore/permission-denied] The caller..." → "firestore-permission-denied"
    """
    match = re.search(r"\[([^\]]+)\]", error_value)
    if match:
        return match.group(1)
    return ""


def _sanitize(text: str) -> str:
    """Lowercase, replace non-alphanum with hyphens, collapse multiples."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)


def _build_branch_name(linear_identifier: str, parsed_issue: dict) -> str:
    """Build a descriptive branch name from Linear ticket and error info.

    Format: fix/<linear-id>-<error-code>-in-<function>
    Example: fix/eng-42-type-error-in-charge

    Priority for the error part:
      1. Bracketed code from error_value (e.g. "[auth/invalid-credential]")
      2. First ~40 chars of error_value text
      3. error_type (often just "Error", used as last resort)

    The function/location suffix comes from error_function or culprit.
    """
    prefix = _sanitize(linear_identifier) if linear_identifier else "fix"

    error_value = parsed_issue.get("error_value", "")
    error_type = parsed_issue.get("error_type", "")
    error_function = parsed_issue.get("error_function", "")
    culprit = parsed_issue.get("culprit", "")

    # 1) Try bracketed code from error_value  e.g. "[firestore/permission-denied]"
    error_code = _extract_error_code(error_value)
    if error_code:
        error_part = _sanitize(error_code)
    elif error_value:
        # 2) Use first meaningful chunk of error_value
        error_part = _sanitize(error_value[:50])
    elif error_type and error_type.lower() != "error":
        # 3) error_type if it's not the generic "Error"
        error_part = _sanitize(error_type)
    else:
        error_part = "bug-fix"

    # Function/location suffix: prefer metadata.function, then extract from culprit
    func = ""
    if error_function:
        func = _sanitize(error_function)
    elif culprit:
        # culprit like "getGames(src/Models/Games)" → extract function name before "("
        func_match = re.match(r"([^(]+)", culprit)
        if func_match:
            func = _sanitize(func_match.group(1).strip())

    if func:
        desc = f"{error_part}-in-{func}"
    else:
        desc = error_part

    branch_name = f"fix/{prefix}-{desc}"

    # Truncate to 60 chars without cutting mid-word
    if len(branch_name) > 60:
        truncated = branch_name[:60]
        last_hyphen = truncated.rfind("-")
        if last_hyphen > len(f"fix/{prefix}"):
            truncated = truncated[:last_hyphen]
        branch_name = truncated

    return branch_name


def create_github_branch(tool_context: ToolContext) -> dict:
    """Create a new branch from the default branch HEAD.

    Reads ``_linear_ticket_data`` and ``parsed_issue`` from session state to
    build a descriptive branch name deterministically (no LLM guessing).

    Stores the result in ``tool_context.state["_branch_data"]`` for downstream tools.

    Returns:
        A dict with branch_name, sha, and ref.
    """
    linear_data = tool_context.state.get("_linear_ticket_data", {})
    if isinstance(linear_data, str):
        linear_data = json.loads(linear_data)
    linear_id = linear_data.get("identifier", "") if isinstance(linear_data, dict) else ""

    parsed_issue = tool_context.state.get("parsed_issue", {})
    if isinstance(parsed_issue, str):
        parsed_issue = json.loads(parsed_issue)
    if not isinstance(parsed_issue, dict):
        parsed_issue = {}

    branch_name = _build_branch_name(linear_id, parsed_issue)

    repo = _get_repo()
    default_branch = repo.default_branch
    source = repo.get_branch(default_branch)

    try:
        ref = repo.create_git_ref(
            ref=f"refs/heads/{branch_name}",
            sha=source.commit.sha,
        )
        sha = source.commit.sha
        ref_str = ref.ref
        logger.info("Created branch %s from %s (%s)", branch_name, default_branch, sha)
    except GithubException as exc:
        if exc.status == 422 and "Reference already exists" in str(exc.data):
            # Branch exists from a previous run — reuse it
            existing = repo.get_branch(branch_name)
            sha = existing.commit.sha
            ref_str = f"refs/heads/{branch_name}"
            logger.info("Branch %s already exists (sha=%s), reusing", branch_name, sha)
        else:
            raise

    result = {
        "branch_name": branch_name,
        "sha": sha,
        "ref": ref_str,
    }
    tool_context.state["_branch_data"] = result
    return result


def open_pull_request(
    title: str,
    body: str,
    tool_context: ToolContext,
) -> dict:
    """Open a pull request from the fix branch to the default branch.

    Reads ``branch_name`` from ``tool_context.state["_branch_data"]["branch_name"]``
    so the exact branch name is used regardless of LLM text extraction.

    Returns:
        A dict with pr_number, url, and title on success. On 422 "no commits
        between base and head" (fix step did not commit), returns the same keys
        with None and error/message so the pipeline does not crash.
    """
    branch_data = tool_context.state.get("_branch_data", {})
    branch_name = branch_data.get("branch_name", "") if isinstance(branch_data, dict) else ""
    if not branch_name:
        return {
            "pr_number": None,
            "url": None,
            "title": None,
            "error": "no_branch",
            "message": "No branch_name found in session state (_branch_data). Branch creation may have failed.",
        }

    repo = _get_repo()
    try:
        pr = repo.create_pull(
            title=title,
            body=body,
            head=branch_name,
            base=repo.default_branch,
        )
    except GithubException as e:
        if e.status == 422 and getattr(e, "data", None) and isinstance(e.data, dict):
            errors = e.data.get("errors") or []
            no_commits = any(
                err.get("code") == "custom"
                and "No commits between" in str(err.get("message", ""))
                for err in errors
            )
            if no_commits:
                logger.warning(
                    "Cannot create PR: no commits between %s and %s (fix step did not push a commit)",
                    repo.default_branch,
                    branch_name,
                )
                return {
                    "pr_number": None,
                    "url": None,
                    "title": None,
                    "error": "no_commits",
                    "message": f"No commits between {repo.default_branch} and {branch_name}; fix step did not produce a commit.",
                }
        raise
    logger.info("Opened PR #%s: %s", pr.number, pr.html_url)
    return {
        "pr_number": pr.number,
        "url": pr.html_url,
        "title": pr.title,
    }
