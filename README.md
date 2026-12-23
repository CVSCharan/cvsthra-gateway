# ORP Gateway

**Your local control layer for AI development.**

**ORP Gateway** sits between your AI coding tools and model providers. It routes requests across models, tracks usage and costs locally, and applies configurable guardrails—all through a loopback gateway (`127.0.0.1:4000`) and an integrated developer workspace.

> **Part of Open Router Platform (ORP):**
> - **`orp-gateway` (Local Edition · this repo):** Local model routing, model intelligence, developer integrations, and SQLite FinOps.
> - **[`orp-cloud`](https://github.com/CVSCharan/orp-cloud) (Cloud Edition):** Multi-tenant BYOK control plane, centralized usage governance, remote MCP, and sandbox-based job orchestration.
>
> *Independent open-source notice: ORP is an independent MIT-licensed project. It integrates with OpenRouter as an upstream model provider and is not affiliated with or endorsed by OpenRouter.*

---

## Core Capabilities

1. **Intelligent Model Routing:** Virtual task profiles (`router/auto`, `router/coding`, `router/plan`, `router/reasoning`, `router/fast`, `router/free`) with configurable Primary → Fallback chains, prompt caching, and live provider cooldowns.
2. **AI FinOps:** Local SQLite WAL ledger (`gateway.db`) with request-level token & cost accounting (`$ USD` / `₹ INR`), configurable soft/hard monthly budget thresholds, 14-day analytics, and CSV/JSON/Markdown exports.
3. **Agent Guardrails:** Known-pattern outbound secret redaction (`sk-`, `ghp_`, `AKIA`, PEM blocks), hash-based repeated tool-call/diff loop detection, and per-profile token ceilings.
4. **Developer Workspace:** Embedded `shadcn/ui` Web UI (`http://127.0.0.1:4000/`) with multi-chat, `$0` prompt optimization, isolated `.worktrees/<task>` workflows, `stdio` MCP server (`orp-gateway mcp`), and 1-command IDE auto-wiring (`orp-gateway connect`).
5. **Model Intelligence:** Master Brain Top-5 rankings across 6 categories, live 30-minute endpoint telemetry, 2–4 model comparison, and UCB1 local outcome feedback (`orp-gateway rank`).
6. **Optional GenAI Observability (OTel Phase 1, unreleased):** API-only OpenTelemetry — one logical non-streaming span per OpenRouter request (primary + retry) with GenAI semantic attributes, via the optional `orp-gateway[otel]` extra and `ORP_OTEL_ENABLED`; an embedder-configured SDK/exporter is required for export (see [docs/otel-phase1-spec.md](./docs/otel-phase1-spec.md)).

---

## Local vs. Upstream Boundary

- **Local control plane, with requests routed to your configured AI providers.** Your gateway, `GATEWAY_API_KEY`, SQLite usage ledger, and `.worktrees/` remain on your machine.
- When configured with OpenRouter (or a custom provider), sanitized prompts are sent to that external provider for inference.

---

## Quickstart (< 5 Minutes)

### Prerequisites
- [`git`](https://git-scm.com/)
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (Python 3.11+, pinned to `3.13` in `.python-version`)
- An [OpenRouter API key](https://openrouter.ai/) *(recommended: set a spending limit on your OpenRouter key with auto-top-up OFF as an upstream safeguard)*

### 1. Install
```bash
# Option A: Zero-clone global install via uv
uv tool install git+https://github.com/CVSCharan/orp-gateway.git

# Option B: Clone & install locked dependencies for local development
git clone https://github.com/CVSCharan/orp-gateway.git
cd orp-gateway
uv sync --locked
```

> **Optional OTel instrumentation:** the default install is unchanged. To enable Phase 1 GenAI spans, install the optional extra (`uv sync --extra otel`), configure an OpenTelemetry SDK/provider/exporter in your embedding environment (the gateway installs none; with no SDK every span is a no-op and nothing is exported), and set `ORP_OTEL_ENABLED=true` (optional `ORP_OTEL_SERVICE_NAME`, default `orp-gateway`). See [docs/otel-phase1-spec.md](./docs/otel-phase1-spec.md).

### 2. Initialize & Start
```bash
# 1-command setup (writes ~/.config/orp-gateway/.env & starts background OS daemon)
orp-gateway setup

# Or run manually inside a cloned repo:
uv run orp-gateway init
uv run orp-gateway doctor --network
uv run orp-gateway serve
```
- **Web Cockpit:** Open `http://127.0.0.1:4000/` (auto-connects when `GATEWAY_API_KEY` is set in `.env`, or paste your key and click **Connect**).
- **Connect IDEs in 1 Command:** `orp-gateway connect <opencode|claude|cursor|continue>` (creates automatic `.bak` backups before merging config).

---

## CLI Commands

| Command | Description |
| :--- | :--- |
| `orp-gateway setup` | One-command `gh`-style setup (`~/.config/orp-gateway/.env` + background OS daemon). |
| `orp-gateway init` | Creates `.env`, generates `GATEWAY_API_KEY`, and initializes SQLite & log directories. |
| `orp-gateway serve` | Starts the local gateway & Web UI strictly on loopback (`127.0.0.1` or `::1`). Auto-loads `.env` into the process environment (no `uvicorn --env-file` needed). Pass `--debug` for verbose request/auth/config diagnostics (or `ORP_DEBUG=1`). |
| `orp-gateway doctor` | Checks Python `>=3.11`, `.env`, port `4000`, and writable dirs (`--network` tests OpenRouter; `--bundle` exports sanitized JSON diagnostics). |
| `orp-gateway spend` | Summarizes SQLite monthly spend, cached-token savings, and role/model breakdowns (`--live` syncs OpenRouter). |
| `orp-gateway budget` | Views or adjusts monthly soft/hard USD budget caps (`--soft`, `--cap`) in `.env` and SQLite. |
| `orp-gateway mcp` | Runs the stdio MCP server exposing budget, Master Brain Top-5, `orp_recommend_model`, and `.worktrees/` tools. |
| `orp-gateway brain` | Runs Master Brain categorized catalog & Top-5 rankings (`--refresh`, `--category`). |
| `orp-gateway sync-models` | Checks `GET /api/v1/models` for new releases, price drops, and deprecations (`--apply` for `:free`). |
| `orp-gateway smoke-test` | Runs 4-case validation (`tool_call`, `diff_edit`, `json_mode`, `reasoning`) before promoting models. |
| `orp-gateway service` | Installs/uninstalls native OS autostart (`install [--dry-run]`, `uninstall`). |
| `orp-gateway update` | Pulls latest verified release tag (`v*`), runs `pytest`, and rolls back on failure. |
| `orp-gateway rank` | Displays UCB1 outcome-feedback rankings per role from SQLite telemetry. |
| `orp-gateway digest` | Prints daily FinOps analytics digest (`--send` pushes to Telegram). |
| `orp-gateway worktree` | Manages ParaDev-style isolated `.worktrees/` (`create`, `list`, `diff`, `merge`, `remove`). |
| `orp-gateway connect <ide>` | Auto-configures `opencode`, `claude`, `cursor`, or `continue` with `.bak` backup. |

---

## Virtual Model Profiles (`config/profiles.yaml`)

| Profile | Purpose |
| :--- | :--- |
| `router/autocomplete` | Fast inline tab-autocomplete (FIM) for Continue |
| `router/fast` | Low-cost utility tasks (summaries, commit messages, formatting, Q&A) |
| `router/plan` | Architect / Planning mode (Roo Code Architect) |
| `router/coding` | Multi-file code edits & tool calls (Roo Code Code mode) |
| `router/reasoning` | Deep debugging & loop-escalation tier |
| `router/free` | Zero-cost sandbox (`openrouter/free`) |
| `router/auto` | Zero-cost heuristic router delegating to `autocomplete`, `fast`, `plan`, or `coding` |

---

## Security, Privacy & Budget Behavior

- **Loopback binding:** Binds strictly to `127.0.0.1:4000` (refuses `0.0.0.0`) and requires `GATEWAY_API_KEY` on `/v1/*` and `/api/*`.
- **Known-pattern secret redaction:** `src/secret_guard.py` scans outbound prompts for common credential patterns (`sk-`, `ghp_`, `AKIA`, PEM blocks) when `REDACT_OUTBOUND_SECRETS=True`. This is pattern-based outbound redaction, not universal DLP.
- **Budget threshold behavior:** The gateway checks the SQLite spend ledger before each upstream request against your configured thresholds (e.g. `$10` soft alert / `$15` monthly cap in the default example config). Under high concurrency, multiple in-flight requests can pass the pre-request check simultaneously—always set an upstream spending limit on your OpenRouter key as a second safeguard.
- **No secrets in git:** `.env`, `logs/`, `data/`, and `*.db` are git-ignored and checked by `gitleaks` in CI.

---

## Repository Structure

```text
orp-gateway/
├── src/
│   ├── gateway.py           # FastAPI proxy (/v1/chat/completions, /v1/messages, /v1/responses), /api/*, & Web UI
│   ├── hermes_bridge.py     # Hermes Agent CLI detection & sanitized SSE subprocess bridge
│   ├── routes_hermes.py     # APIRouter for /api/hermes/status and /api/hermes/run
│   ├── routes_workspace.py  # APIRouter for /api/workspaces*, /api/context/*, and /api/worktrees*
│   ├── anthropic_adapter.py # Anthropic Messages API <-> OpenAI translator for Claude Code
│   ├── responses_adapter.py # OpenAI Responses API (/v1/responses) translator for OpenCode & Codex CLI
│   ├── secret_guard.py      # Known-pattern outbound secret-redaction firewall
│   ├── cli.py               # Cross-platform orp-gateway CLI
│   ├── config.py            # Settings, platformdirs paths, profiles.yaml loader
│   ├── db.py                # Embedded SQLite (WAL) FinOps ledger, chats & telemetry store
│   ├── alerts.py            # Live OpenRouter /api/v1/key sync, Telegram alerts & daily digest
│   ├── bandit.py            # Pure-Python UCB1 outcome-feedback model ranker
│   ├── router.py            # Zero-cost router/auto heuristic classifier
│   ├── loop_guard.py        # Hash-based 3-repeat loop detector
│   ├── master_brain.py      # Categorized catalog, USD/INR pricing & Top-5 Master Brain ranker
│   ├── harness_opt.py       # KV-cache prefix stabilizer, stale tool compactor & failure cooldown
│   ├── custom_providers.py  # Custom OpenAI-compatible AI provider registry & key storage
│   ├── otel.py              # API-only GenAI OTel spans (optional extra; off by default)
│   ├── mcp_registry.py      # Custom MCP servers registry, tool inspection & schema-token meter
│   ├── mcp_server.py        # Zero-dependency stdio MCP server (budget, Master Brain, recommendations, worktrees)
│   ├── sync_models.py       # OpenRouter catalog diff & docs/model-updates.md generator
│   ├── smoke_test.py        # 4-case model promotion gate
│   ├── service.py           # Windows/macOS/Linux autostart generator
│   ├── update.py            # Tagged-release updater with test rollback
│   ├── worktrees.py         # ParaDev-style isolated git worktree orchestrator
│   ├── context_tools.py     # Read-only @File, @Git Diff & @GitHub context helpers
│   └── ui/dist/             # Compiled shadcn/ui + React static bundle served at /
├── web/                     # Vite + React + TypeScript + Tailwind v4 + shadcn/ui source
├── config/profiles.yaml     # Virtual model profiles & static param allow/deny lists
├── ide/                     # Roo Code, Continue, OpenCode, Hermes, .rooignore, AGENTS.template.md
├── docs/                    # Context hub, architecture, progress tracker, troubleshooting
├── tests/                   # Hermetic pytest suite (149 tests incl. OTel Phase 1 on its branch) + web Vitest suite (12 tests)
├── Dockerfile / compose.yaml # Optional container runtime (127.0.0.1:4000:4000 only)
└── .github/                 # 3-OS Python CI + web-build + gitleaks, templates, CODEOWNERS
```

---

## Documentation & Governance

- [docs/user-guide.md](./docs/user-guide.md) — End-to-end user guide (diagrams, Web UI, VS Code, guardrails, daily routine)
- [docs/README.md](./docs/README.md) — Context-retrieval hub & status summary
- [docs/architecture.md](./docs/architecture.md) — System architecture, routing policy, and SQLite data model
- [docs/progress.md](./docs/progress.md) — Implementation milestones & decision log
- [docs/troubleshooting.md](./docs/troubleshooting.md) — `orp-gateway doctor` & runtime troubleshooting guide
- [docs/otel-phase1-spec.md](./docs/otel-phase1-spec.md) — GenAI OTel Phase 1 specification & implementation record (Rev 7)
- [ide/roo-code-setup.md](./ide/roo-code-setup.md) · [ide/opencode-setup.md](./ide/opencode-setup.md) · [ide/hermes-agent-setup.md](./ide/hermes-agent-setup.md) — Client setup guides
- [CHANGELOG.md](./CHANGELOG.md) · [CONTRIBUTING.md](./CONTRIBUTING.md) · [SECURITY.md](./SECURITY.md) · [LICENSE](./LICENSE)
