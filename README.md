# autofix-agent

**Turn production errors into pull requests, automatically.**

An open-source AI agent that watches your monitoring tools (Sentry, Datadog, or anything with a webhook), understands the error, writes the fix, and opens a pull request — while you sleep.

```
  Monitoring webhook  ─►  Linear ticket  ─►  GitHub branch  ─►  Claude fix  ─►  PR
   (Sentry, Datadog,
      bring-your-own)
```

Built with Google's Agent Development Kit (ADK), FastAPI, and Claude. Self-hosted, BYO API keys, one Cloud Run service.

---

## Why another autofix?

| | Sentry Seer | GitHub Copilot Autofix | **autofix-agent** |
|---|:---:|:---:|:---:|
| Input source | Sentry only | GitHub code scanning only | **Any webhook** (Sentry, Datadog, logs, custom) |
| Self-hostable | ❌ | ❌ | ✅ |
| Bring your own model | ❌ | ❌ | ✅ (Claude today; adapter pattern for others) |
| Ticket + branch + PR in one flow | Partial | ❌ (PR only) | ✅ |
| Hackable pipeline | ❌ | ❌ | ✅ (each step is a swappable agent/tool) |

The unique bet: **the source is pluggable**. Any tool that emits an error signal can drop into the pipeline.

---

## Features

- 🔌 **Pluggable input sources.** Sentry and Datadog ship built in. Add Rollbar, New Relic, Grafana, plain logs — anything with a webhook — by writing a ~100-line adapter.
- 🧠 **Claude-generated fixes.** Sends the complete failing file + error context to Claude Sonnet 4, receives the complete fixed file back, commits it. Retries on truncation or prose responses.
- 🎫 **Structured Linear tickets** with priority mapping, Sentry/Datadog links, and full stacktraces.
- 🌿 **Deterministic branch naming** derived from Linear ticket ID + error code (no LLM guesswork): `fix/ENG-42-firestore-permission-denied-in-getgames`.
- 🐙 **Pull requests** with summary, source link, Linear link, and one-line explanatory comments at the fix site.
- 🚦 **Severity-aware filtering.** Only high-priority alerts trigger the pipeline — configurable per source.
- 🔐 **Per-source auth.** HMAC for Sentry, shared-secret header for Datadog, and your own scheme for new adapters.
- ☁️ **One-command deploy** to Google Cloud Run via the bundled `cloudbuild.yaml`.

---

## Supported Sources

| Source | Status | Auth | Filtering |
|---|---|---|---|
| Sentry | ✅ Built in | HMAC-SHA256 (`sentry-hook-signature`) | `action=created` + `level ∈ {error, fatal}` |
| Datadog | ✅ Built in | Shared secret (`X-Autofix-Secret`) | `alert_transition ∈ {Triggered, Re-Triggered}` + `priority ∈ {P1, P2}` |
| Rollbar | 🙏 PRs welcome | — | — |
| New Relic | 🙏 PRs welcome | — | — |
| Grafana / Loki | 🙏 PRs welcome | — | — |
| Plain logs / syslog | 🙏 PRs welcome | — | — |

Want another one? [See "Adding a source"](#adding-a-source) — the adapter pattern is intentionally tiny.

---

## Quickstart

### 1. Prerequisites

- Python 3.11+
- An Anthropic API key ([console.anthropic.com](https://console.anthropic.com))
- A GitHub repo you can push to (PAT with `repo` scope, or a GitHub App installation)
- A Linear workspace + API key ([linear.app/settings/api](https://linear.app/settings/api))

### 2. Clone and install

```bash
git clone https://github.com/abgaryanharutyun/autofix-agent.git
cd autofix-agent/services/autofix
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure

```bash
cp .env.example .env
```

Fill in at minimum:

```env
ANTHROPIC_API_KEY=sk-ant-...
GITHUB_TOKEN=ghp_...
GITHUB_REPO=your-org/your-repo
LINEAR_API_KEY=lin_api_...
LINEAR_TEAM_ID=<team-uuid>
```

Optional secrets (omit for dev-mode / no-auth webhooks):

```env
SENTRY_CLIENT_SECRET=...        # enables HMAC verification on /webhooks/sentry
SENTRY_AUTH_TOKEN=...           # fetches richer stacktraces via Sentry REST API
DATADOG_WEBHOOK_SECRET=...      # enables X-Autofix-Secret check on /webhooks/datadog
```

### 4. Run

```bash
uvicorn server.main:app --port 8000 --reload
```

### 5. Verify

```bash
# Health + list registered source adapters
curl -s localhost:8000/health | jq
# → {"status":"ok","sources":["datadog","sentry"]}

# Fire a sample Sentry webhook
curl -X POST localhost:8000/webhooks/sentry \
  -H "Content-Type: application/json" \
  -d @tests/fixtures/sentry_webhook_payload.json
# → 202 Processing sentry issue <id>

# ...or a sample Datadog webhook
curl -X POST localhost:8000/webhooks/datadog \
  -H "Content-Type: application/json" \
  -d @tests/fixtures/datadog_webhook_payload.json
# → 202 Processing datadog issue <id>
```

Watch the uvicorn terminal — you'll see each sub-agent's trace, the Linear ticket URL, the branch name, the commit SHA, and the PR URL.

### 6. Expose it to the real thing

For Sentry/Datadog to actually post to your dev server, tunnel with ngrok:

```bash
ngrok http 8000
# Then point Sentry/Datadog at https://<random>.ngrok.io/webhooks/sentry (or /webhooks/datadog)
```

---

## What you get

### Linear ticket (example)

> **[Bug] TypeError: Cannot read property 'amount' of undefined in CheckoutService.charge**
>
> **Summary:** `CheckoutService.charge` assumes the `order` argument always has an `amount` field, but some orders created through the legacy checkout flow arrive without one. The call fails in production whenever those orders hit the new service.
>
> **Code location:** [`src/services/checkout.ts:42`](https://github.com/acme/example-app/blob/main/src/services/checkout.ts#L42)
>
> **Source:** Datadog — https://app.datadoghq.com/apm/error-tracking/issue/7421980123
>
> **Stack trace:**
> ```
>   File "src/services/checkout.ts", line 42, in CheckoutService.charge *
>     return stripe.charges.create({ amount: order.amount, currency: 'usd' });
>   File "src/orders/process.ts", line 108, in processOrder
>     return checkoutService.charge(order);
> ```

### Pull request (example)

> **fix: TypeError: Cannot read property 'amount' of undefined in CheckoutService.charge**
>
> This PR auto-fixes a production bug reported via Datadog.
>
> - **Source:** [Datadog issue #7421980123](https://app.datadoghq.com/apm/error-tracking/issue/7421980123)
> - **Linear:** [ACME-42](https://linear.app/acme/issue/ACME-42)
> - **File changed:** `src/services/checkout.ts`
>
> `CheckoutService.charge` now validates that `order.amount` is a positive number before calling Stripe, and throws a typed `InvalidOrderError` otherwise — so upstream callers can handle the case explicitly instead of a vague `TypeError`.

---

## Adding a source

New monitoring tools take three steps:

**1.** Create `sources/<name>/adapter.py`:

```python
from typing import ClassVar
from ..base import NormalizedIssue


class RollbarAdapter:
    name: ClassVar[str] = "rollbar"

    def verify(self, body: bytes, headers: dict[str, str]) -> bool:
        # HMAC, shared secret, whatever Rollbar sends
        ...

    def should_process(self, payload: dict) -> tuple[bool, str]:
        if payload.get("event_name") != "new_item":
            return False, f"event_name={payload.get('event_name')!r}"
        return True, ""

    def parse(self, payload: dict) -> NormalizedIssue:
        item = payload["data"]["item"]
        return NormalizedIssue(
            source=self.name,
            external_id=str(item["id"]),
            permalink=item["url"],
            title=item["title"],
            error_type=item["body"]["trace"]["exception"]["class"],
            error_value=item["body"]["trace"]["exception"]["message"],
            filename=item["body"]["trace"]["frames"][-1]["filename"],
            line_number=item["body"]["trace"]["frames"][-1]["lineno"],
            stacktrace=_format_frames(item["body"]["trace"]["frames"]),
            severity=item["level"],
        )

    def detect(self, payload: dict) -> bool:
        return payload.get("event_name") == "new_item"
```

**2.** Register it in `sources/rollbar/__init__.py`:

```python
from ..registry import register
from .adapter import RollbarAdapter

register(RollbarAdapter)
```

**3.** Import the package once, in `sources/__init__.py`:

```python
from . import rollbar  # noqa: F401
```

That's it. `POST /webhooks/rollbar` now routes to your adapter. No changes to the server, the agent pipeline, or any downstream tool.

See `sources/datadog/adapter.py` for a complete worked example, or `sources/base.py` for the full `NormalizedIssue` contract.

---

## Architecture

```
        Sentry webhook    Datadog webhook    <your new source…>
              │                 │                    │
              ▼                 ▼                    ▼
┌──────────────────────────────────────────────────────────────┐
│  FastAPI   POST /webhooks/{source}                           │
│             │                                                │
│             ▼                                                │
│   ┌─────────────────────────────┐                            │
│   │  sources/ registry          │  adapter.verify()          │
│   │  ─ SentryAdapter            │  adapter.should_process()  │
│   │  ─ DatadogAdapter           │  adapter.parse()           │
│   │  ─ <your adapter>           │    → NormalizedIssue       │
│   └─────────────────────────────┘                            │
│             │                                                │
│             ▼ BackgroundTask                                 │
│  ADK SequentialAgent (autofix_pipeline)                      │
│    1. issue_parser     → ensure_parsed_issue       (Haiku)   │
│    2. linear_creator   → create_linear_ticket      (Sonnet)  │
│    3. branch_creator   → create_github_branch      (Haiku)   │
│    4. code_fixer       → implement_fix_with_claude (Haiku)   │
│    5. pr_creator       → open_pull_request         (Sonnet)  │
└────────┬────────────────────┬────────────────────┬───────────┘
         │                    │                    │
     Linear API          GitHub API          Anthropic API
      (ticket)       (branch, file, PR)     (orchestration +
                                             code generation)
```

Orchestration agents that only call a zero-arg tool use **Claude Haiku 4.5** (cheap, fast). Agents that compose text (ticket descriptions, PR bodies) use **Claude Sonnet 4**. The actual code fix inside `implement_fix_with_claude` also uses **Sonnet 4** via a direct Anthropic SDK call — no Haiku shortcuts for the part that matters.

State flows through the ADK session under stable keys (`parsed_issue`, `_linear_ticket_data`, `_branch_data`) — structured dicts written by the tools, not parsed out of LLM text, so downstream steps always read reliable typed values.

---

## Configuration

| Variable | Required | Purpose |
|---|:---:|---|
| `ANTHROPIC_API_KEY` | ✅ | Powers all agents + code fix generation |
| `GITHUB_REPO` | ✅ | Target repo in `owner/repo` format |
| `GITHUB_TOKEN` | one of | Personal access token with `repo` scope |
| `GITHUB_APP_ID` + `GITHUB_APP_INSTALLATION_ID` + `GITHUB_APP_PRIVATE_KEY` | one of | GitHub App credentials (alternative to PAT) |
| `LINEAR_API_KEY` | ✅ | Linear auth (passed as raw `Authorization` header) |
| `LINEAR_TEAM_ID` | ✅ | UUID of the Linear team for new tickets |
| `GITHUB_DEFAULT_BRANCH` | | Default: `main` |
| `SENTRY_CLIENT_SECRET` | | Enable Sentry HMAC verification |
| `SENTRY_AUTH_TOKEN` | | Enable Sentry REST API stacktrace enrichment |
| `DATADOG_WEBHOOK_SECRET` | | Enable `X-Autofix-Secret` header check for Datadog |

Per-source secrets are optional — when unset, the adapter's `verify()` returns `True` (dev-friendly). **Set them in production.**

Full reference: [`services/autofix/.env.example`](services/autofix/.env.example).

---

## Deployment

### Google Cloud Run (bundled)

From the repo root:

```bash
gcloud builds submit --config cloudbuild.yaml
```

`cloudbuild.yaml` builds the Docker image, tags it with the commit SHA + `latest`, and deploys to a Cloud Run service named `autofix` in `us-central1`. Customize as needed.

### Docker (any host)

```bash
cd services/autofix
docker build -t autofix .
docker run -p 8080:8080 --env-file .env autofix
```

The container runs as a non-root user, listens on `$PORT` (default 8080).

### Other platforms

It's a vanilla FastAPI app — any platform that runs Python 3.11 + a container works: Railway, Render, Fly.io, Kubernetes, a bare VM. No platform-specific hooks.

---

## Project structure

```
autofix-agent/
├── services/
│   └── autofix/
│       ├── sources/                       # Pluggable source adapter system
│       │   ├── base.py                    # NormalizedIssue + SourceAdapter Protocol
│       │   ├── registry.py
│       │   ├── sentry/adapter.py
│       │   └── datadog/adapter.py
│       ├── agents/autofix/
│       │   ├── agent.py                   # SequentialAgent + 5 sub-agents
│       │   └── tools/                     # Linear, GitHub, Claude, issue-parse
│       ├── server/main.py                 # FastAPI + /webhooks/{source}
│       ├── tests/                         # 39 tests covering routing + adapters
│       ├── Dockerfile
│       └── .env.example
├── cloudbuild.yaml
├── pyproject.toml
└── README.md
```

The `services/` layout is monorepo-ready — drop additional agents alongside `autofix/` if you grow the project.

---

## Roadmap

Priorities we'd love help with:

- [ ] **Additional source adapters** — Rollbar, New Relic, Grafana, Bugsnag, AWS CloudWatch, plain syslog / Vector
- [ ] **Pluggable ticket backend** — Jira and GitHub Issues alongside Linear
- [ ] **Pluggable VCS** — GitLab and Bitbucket alongside GitHub
- [ ] **Pluggable LLM** — OpenAI / Google / local models behind the same fix interface
- [ ] **Confidence scoring** — let the agent refuse the fix when the signal is weak instead of guessing
- [ ] **Test generation** — write a regression test alongside the fix
- [ ] **Dry-run mode** — produce the PR diff without committing, for review-first workflows

Open an issue if you want to tackle one (or propose another).

---

## Contributing

PRs welcome. The easiest contribution is a **new source adapter** — they're self-contained, well-tested against a fixture, and unlock a whole ecosystem.

```bash
git clone https://github.com/abgaryanharutyun/autofix-agent.git
cd autofix-agent/services/autofix
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest tests/ -v        # 39 tests; all should pass before you start
```

Tips for adapter PRs:
- Add a JSON fixture under `tests/fixtures/<source>_webhook_payload.json`
- Mirror the `test_sources.py::TestDatadog*` classes for your adapter
- Document your expected payload shape in the adapter docstring
- If your source needs auth, honor the "no secret env var → dev-mode skip" pattern

Please open an issue first for anything that changes the `NormalizedIssue` contract or the agent pipeline structure.

---

## FAQ

**Will it commit bad code?** Possibly — this is an AI tool. The fix flow is intentionally gated: commits go to a new branch, a PR is opened, CI runs, a human reviews. Nothing merges automatically. Run on a non-critical repo first, tune the filters, add tests.

**How much will it cost in Claude usage?** Orchestration uses Haiku (cents). The fix step uses Sonnet and sends ~full-file context — budget ~$0.02–$0.10 per invocation depending on file size. Filter aggressively in `should_process()` to avoid burning tokens on low-priority alerts.

**Does it work with private repos?** Yes. The GitHub token/App you provide determines repo access.

**Can I use a different model?** Today it's Claude-only. The `code_fixer` tool (`agents/autofix/tools/claude_tools.py`) is the single file to swap if you want to add OpenAI/Gemini/local — this is on the roadmap.

**Will it work for my language?** The pipeline is language-agnostic — it treats files as text and asks Claude to return fixed text. It's been tested on TypeScript, Python, and Go. Quality depends on Claude's understanding of the language and your error context.

---

## License

MIT — see [`LICENSE`](LICENSE).

---

## Credits

- [Google Agent Development Kit](https://github.com/google/adk-python) — the agent framework
- [Anthropic Claude](https://www.anthropic.com/claude) — the brains
- [FastAPI](https://fastapi.tiangolo.com), [PyGithub](https://github.com/PyGithub/PyGithub), [Linear API](https://developers.linear.app)

If you build something interesting on top of this — a new adapter, a whole fork, a different vertical — please open an issue or PR. Happy fixing. 🛠️
