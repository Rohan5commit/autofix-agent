# Autofix

Automated bug fix pipeline with pluggable input sources: monitoring webhook (Sentry, Datadog, …) → source adapter normalizes payload → Linear ticket → GitHub branch → Claude generates code fix → open PR.

## Tech Stack

- **Google ADK** (Python) — agent framework (`SequentialAgent` + `LlmAgent`)
- **Claude Sonnet 4** (`claude-sonnet-4-20250514`) — orchestration model for all sub-agents + code fix generation via Anthropic SDK
- **FastAPI** — webhook server
- **PyGithub** — branch/PR/file operations (no local clone, uses Contents API)
- **Linear GraphQL API** — ticket creation
- **Sentry API** — optional stacktrace enrichment
- Python 3.11+

## Project Structure

```
autofix-agent/
├── services/
│   └── autofix/                         # 1 Cloud Run service
│       ├── Dockerfile
│       ├── requirements.txt
│       ├── .env.example
│       ├── sources/                     # Pluggable source adapter system
│       │   ├── __init__.py              # Exports registry + auto-imports bundled adapters
│       │   ├── base.py                  # NormalizedIssue + SourceAdapter Protocol
│       │   ├── registry.py              # register / get / detect / all_sources
│       │   ├── sentry/
│       │   │   ├── adapter.py           # SentryAdapter (verify + should_process + parse)
│       │   │   └── schemas.py           # Pydantic Sentry payload models
│       │   └── datadog/
│       │       └── adapter.py           # DatadogAdapter
│       ├── agents/                      # ADK agents dir (used by `adk web agents/`)
│       │   └── autofix/                  # Agent package (exports root_agent — source-agnostic)
│       │       ├── agent.py             # SequentialAgent + 5 LlmAgent sub-agents (autofix_pipeline)
│       │       └── tools/
│       │           ├── issue_tools.py   # ensure_parsed_issue (source-agnostic)
│       │           ├── linear_tools.py
│       │           ├── github_tools.py
│       │           └── claude_tools.py
│       ├── server/
│       │   └── main.py                  # FastAPI app, POST /webhooks/{source}, GET /health
│       └── tests/
│           ├── test_sources.py          # registry + adapter parsing/verification
│           ├── test_webhook.py          # endpoint integration (Sentry + Datadog)
│           └── fixtures/
│               ├── sentry_webhook_payload.json
│               └── datadog_webhook_payload.json
├── cloudbuild.yaml
├── pyproject.toml
└── CLAUDE.md
```

## Source Adapter System

Every input source (Sentry, Datadog, Rollbar, plain logs …) implements `SourceAdapter`:

```python
class SourceAdapter(Protocol):
    name: ClassVar[str]                                         # URL slug
    def verify(self, body: bytes, headers: dict) -> bool: ...   # auth
    def should_process(self, payload: dict) -> tuple[bool, str]: ...
    def parse(self, payload: dict) -> NormalizedIssue: ...
    def detect(self, payload: dict) -> bool: ...                # for ADK-web paste flow
```

`NormalizedIssue` (`sources/base.py`) is the source-agnostic shape every downstream tool reads. Canonical fields: `source`, `external_id`, `permalink`, `title`, `error_type`, `error_value`, `error_function`, `culprit`, `filename`, `line_number`, `stacktrace`, `severity`, `platform`, `occurred_at`, `raw_context`. `to_state_dict()` also emits legacy aliases (`issue_id`, `url`, `level`, `datetime`) so pre-refactor tool code keeps working.

### Adding a new source

1. Create `sources/<name>/adapter.py` with a class implementing `SourceAdapter`.
2. Create `sources/<name>/__init__.py` that registers it: `register(MyAdapter)`.
3. Import the package in `sources/__init__.py` so registration fires at startup.

Requests to `POST /webhooks/<name>` are automatically dispatched — no endpoint changes.

## Agent Pipeline

```
SequentialAgent (root: autofix_pipeline)
  1. issue_parser     → output_key: parsed_issue_summary → tool: ensure_parsed_issue
  2. linear_creator   → output_key: linear_ticket        → tool: create_linear_ticket
  3. branch_creator   → output_key: branch_info          → tool: create_github_branch
  4. code_fixer       → output_key: fix_result           → tool: implement_fix_with_claude
  5. pr_creator       → output_key: pr_result            → tool: open_pull_request
```

Parsing happens in the server, not the agent: `main.py` selects the adapter, calls `adapter.parse(payload)`, and puts `issue.to_state_dict()` in state under `parsed_issue`. Sub-agent 1 (`ensure_parsed_issue`) is a no-op in the webhook flow but handles the ADK web UI path where users paste raw JSON — it uses `sources.detect()` to pick an adapter. State flows through session: each tool stores structured data in state via `ToolContext` for downstream tools to read.

## Webhook Endpoint Behaviour

`POST /webhooks/{source}`:
- **404** `{"status": "unknown_source", "registered": [...]}` — source is not a registered adapter
- **401** — adapter's `verify()` rejected the request (Sentry HMAC mismatch, Datadog wrong `X-Autofix-Secret`)
- **400** — body is not valid JSON
- **200** `{"status": "ignored", "reason": ...}` — adapter's `should_process()` filtered it out
- **202** — pipeline enqueued as a `BackgroundTask`

`GET /health` returns `{"status": "ok", "sources": [...]}`.

### Sentry specifics

- `should_process`: `action == "created"` and `level in (error, fatal)`
- `verify`: HMAC-SHA256 of body with `SENTRY_CLIENT_SECRET`, header `sentry-hook-signature`

### Datadog specifics

- `should_process`: `alert_transition in (Triggered, Re-Triggered)` and `priority in (P1, P2)`
- `verify`: shared secret via `X-Autofix-Secret` header matching `DATADOG_WEBHOOK_SECRET`
- Expected payload shape: see docstring at the top of `sources/datadog/adapter.py`

## Environment Variables

Required: `ANTHROPIC_API_KEY`, `GITHUB_REPO` (owner/repo), `LINEAR_API_KEY`, `LINEAR_TEAM_ID`. GitHub auth: either `GITHUB_TOKEN` (PAT) or GitHub App — set `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, and `GITHUB_APP_PRIVATE_KEY` (PEM string with `\n` for newlines).

Optional per-source:
- `SENTRY_AUTH_TOKEN` (stacktrace enrichment from REST API)
- `SENTRY_CLIENT_SECRET` (webhook HMAC — skipped if unset)
- `DATADOG_WEBHOOK_SECRET` (shared-secret auth for `/webhooks/datadog` — skipped if unset)

Loaded from `services/autofix/.env`.

## Key Implementation Details

- **ToolContext state pattern**: Tools store structured dicts in state with underscore-prefixed keys (`_branch_data`, `_linear_ticket_data`). Downstream tools read these directly — never from LLM text output.
- **State key `parsed_issue` preserved**: the key name stays the same after the refactor so tool code (`github_tools`, `claude_tools`) did not need changes. `NormalizedIssue.to_state_dict()` emits both canonical field names (`permalink`, `severity`, `external_id`) and legacy aliases (`url`, `level`, `issue_id`).
- **Session creation is async**: `await runner.session_service.create_session(...)` — forgetting `await` causes `SessionNotFoundError`
- **InMemoryRunner** created once at module level in `server/main.py`
- **Claude tool** fetches file content from GitHub (base64-decoded), sends complete file + error context to Claude, expects complete fixed file back (no diffs), commits via `repo.update_file()`
- **Branch naming**: Deterministic in the tool itself — extracts error codes from `error_value` (e.g. `[firestore/permission-denied]`) and function names. No LLM involvement. Source-agnostic: works for any adapter that populates `error_value` / `error_function`.
- **Linear auth**: `Authorization` header with raw API key (not Bearer)
- **Signature verification**: gracefully skipped per adapter when the relevant secret env var is unset (dev-friendly)

## Running

```bash
cd services/autofix
pip install -r requirements.txt
# Fill in .env (copy from .env.example)
uvicorn server.main:app --port 8000 --reload
```

## Testing

```bash
cd services/autofix
pytest tests/ -v
```

## Commands

- `cd services/autofix && uvicorn server.main:app --port 8000` — start server
- `cd services/autofix && adk web agents/` — ADK dev UI for interactive agent testing
- `cd services/autofix && pytest tests/ -v` — run tests

## Docker

```bash
cd services/autofix
docker build -t autofix .
docker run -p 8080:8080 --env-file .env autofix
```
