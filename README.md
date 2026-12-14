# ORP Gateway

**ORP (OpenRouter Platform) Gateway** is a self-hosted, cross-platform OpenAI-compatible local AI gateway (`http://127.0.0.1:4000/v1`) with an **embedded local Web UI** (`http://127.0.0.1:4000/`). It gives you a Cursor-style workflow in VS Code (**Roo Code** + **Continue**) and a browser cockpit backed by **OpenRouter**, with strict budget protection and zero cloud hosting.

---

## What Happens When You Run It

1. **Routes requests to the right model:** Exposes virtual profiles (`router/auto`, `router/coding`, `router/plan`, `router/reasoning`, `router/fast`, `router/free`) so planning/coding stays on vetted models while simple tasks use fast or `$0` models.
2. **Protects your wallet before every call:** Tracks spend in an embedded SQLite ledger (`gateway.db`)—warning at `$10`, halting expensive escalations in the `$10–$15` buffer, and stopping paid routes at your `$15/month` hard cap.
3. **Stops stuck agent loops:** Hashes repeated tool calls and edit diffs per session, escalating once to `router/reasoning` or halting cleanly after 3 repeats.
4. **Serves your local cockpit:** Hosts a pre-built `shadcn/ui` Web UI on `http://127.0.0.1:4000/` with Multi-Chat, **`$0` Prompt Optimizer**, **First-Class Workspaces** (`No Workspace` default + multi-repo + `.worktrees/`), **Model Brain** (Top-5 rankings, `Eye` inspector, 2–4 model comparison), **3-Sub-Page FinOps Spend** (`Overview`, `Spend Ledger`, `Breakdowns`), and **Settings** (`⌘,`).

---

## Quickstart (< 5 Minutes)

### Prerequisites
- [`git`](https://git-scm.com/)
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (Python 3.11+, pinned to `3.13` in `.python-version`)
- An [OpenRouter API key](https://openrouter.ai/) (recommended: set a `$15/month` limit with auto-top-up **OFF**)

### Step 1 — Install (1-Command `uv tool` or Clone)
```bash
# Option A: Zero-clone global install via uv
uv tool install git+https://github.com/CVSCharan/orp-gateway.git

# Option B: Clone & install locked dependencies for local development
git clone https://github.com/CVSCharan/orp-gateway.git
cd orp-gateway
uv sync --locked
```

### Step 2 — Initialize Config & Database (or 1-Command `setup`)
```bash
# 1-command gh-style setup (writes ~/.config/orp-gateway/.env & starts background daemon)
orp-gateway setup

# Or inside a cloned repo:
uv run orp-gateway init
```
`init` / `setup` creates `.env` from `.env.example`, generates a random local `GATEWAY_API_KEY`, prompts for your `OPENROUTER_API_KEY` (you can also edit `.env` later), and initializes SQLite + log directories.

### Step 3 — Verify Your Setup
```bash
uv run orp-gateway doctor --network
```
Confirms Python version, `.env` keys, port `4000` availability, writable directories, and live OpenRouter reachability.

### Step 4 — Start the Gateway & Web UI
```bash
uv run orp-gateway serve
```
- **Open the Web UI:** Visit `http://127.0.0.1:4000/` (auto-connects when `GATEWAY_API_KEY` is set in `.env`, or paste your key and click **Connect**).
- **Connect Coding Agents:** Point **Roo Code**, **Continue**, **OpenCode** (`opencode.json`), **Codex CLI** (`/v1/responses`), **Claude Code** (`/v1/messages`), or **Hermes Agent** to `http://127.0.0.1:4000` using the same `GATEWAY_API_KEY` (see [ide/roo-code-setup.md](./ide/roo-code-setup.md) and [ide/opencode-setup.md](./ide/opencode-setup.md)).
- **Optional Autostart:** Run `uv run orp-gateway service install` to start automatically on login (Windows Task Scheduler, macOS `launchd`, or Linux `systemd`).

---

## CLI Commands

| Command | Description |
| :--- | :--- |
| `orp-gateway setup` | One-command `gh`-style setup (`~/.config/orp-gateway/.env` + background OS daemon). |
| `orp-gateway init` | Creates `.env`, generates `GATEWAY_API_KEY`, and initializes SQLite & log directories. |
| `orp-gateway serve` | Starts the local gateway & Web UI strictly on loopback (`127.0.0.1` or `::1`). |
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
| `router/fast` | Zero-risk utility tasks (summaries, commit messages, formatting, Q&A) |
| `router/plan` | Architect / Planning mode (Roo Code Architect) |
| `router/coding` | Multi-file code edits & tool calls (Roo Code Code mode) |
| `router/reasoning` | Deep debugging & loop-escalation tier (strictly capped) |
| `router/free` | Zero-cost sandbox (`openrouter/free`) |
| `router/auto` | Zero-cost heuristic router delegating to `autocomplete`, `fast`, `plan`, or `coding` |

---

## Security & Budget Guardrails

- **Loopback only & secret firewall:** Binds strictly to `127.0.0.1:4000` (refuses `0.0.0.0`), requires `GATEWAY_API_KEY` auth on `/v1/*` and `/api/*`, and redacts accidental `sk-`/`ghp_`/`AKIA`/PEM secrets from outbound prompts (`REDACT_OUTBOUND_SECRETS=True`).
- **Budget caps:** `$15/month` hard cap (`$10` soft alert / `$5` buffer halts `reasoning` & `plan` escalations) + per-profile `max_tokens` ceilings.
- **No secrets in git:** `.env`, `logs/`, `data/`, and `*.db` are git-ignored and guarded by `gitleaks` in pre-commit and CI.

---

## Repository Structure

```text
orp-gateway/
├── src/
│   ├── gateway.py          # FastAPI proxy (/v1/chat/completions, /v1/messages, /v1/responses), /api/*, & Web UI
│   ├── hermes_bridge.py    # Hermes Agent CLI detection & sanitized SSE subprocess bridge
│   ├── routes_hermes.py    # APIRouter for /api/hermes/status and /api/hermes/run
│   ├── routes_workspace.py # APIRouter for /api/workspaces*, /api/context/*, and /api/worktrees*
│   ├── anthropic_adapter.py # Anthropic Messages API <-> OpenAI translator for Claude Code
│   ├── responses_adapter.py # OpenAI Responses API (/v1/responses) translator for OpenCode & Codex CLI
│   ├── secret_guard.py     # Outbound credential/secret-redaction firewall
│   ├── cli.py              # Cross-platform orp-gateway CLI
│   ├── config.py           # Settings, platformdirs paths, profiles.yaml loader
│   ├── db.py               # Embedded SQLite (WAL) FinOps ledger, chats & telemetry store
│   ├── alerts.py           # Live OpenRouter /api/v1/key sync, Telegram alerts & daily digest
│   ├── bandit.py           # Pure-Python UCB1 outcome-feedback model ranker
│   ├── router.py           # Zero-cost router/auto heuristic classifier
│   ├── loop_guard.py       # Hash-based 3-repeat loop detector
│   ├── master_brain.py     # Categorized catalog, USD/INR pricing & Top-5 Master Brain ranker
│   ├── harness_opt.py      # KV-cache prefix stabilizer, stale tool compactor & failure cooldown
│   ├── custom_providers.py # Custom OpenAI-compatible AI provider registry & key storage
│   ├── mcp_registry.py     # Custom MCP servers registry, tool inspection & schema-token meter
│   ├── mcp_server.py       # Zero-dependency stdio MCP server (budget, Master Brain, worktrees)
│   ├── sync_models.py      # OpenRouter catalog diff & docs/model-updates.md generator
│   ├── smoke_test.py       # 4-case model promotion gate
│   ├── service.py          # Windows/macOS/Linux autostart generator
│   ├── update.py           # Tagged-release updater with test rollback
│   ├── worktrees.py        # ParaDev-style isolated git worktree orchestrator
│   ├── context_tools.py    # Read-only @File, @Git Diff & @GitHub context helpers
│   └── ui/dist/            # Compiled shadcn/ui + React static bundle served at /
├── web/                    # Vite + React + TypeScript + Tailwind v4 + shadcn/ui source
├── config/profiles.yaml    # Virtual model profiles & static param allow/deny lists
├── ide/                    # Roo Code, Continue, lean MCP, .rooignore, AGENTS.template.md
├── docs/                   # Context hub, architecture, progress tracker, troubleshooting
├── tests/                  # Hermetic pytest suite (96 tests, external sockets blocked) + web Vitest suite (10 tests)
├── Dockerfile / compose.yaml # Optional container runtime (127.0.0.1:4000:4000 only)
└── .github/                # 3-OS Python CI + web-build + gitleaks, templates, CODEOWNERS
```

---

## Documentation & Governance

- [docs/user-guide.md](./docs/user-guide.md) — **Start here:** visual end-to-end user guide (diagrams, Web UI, VS Code, guardrails, daily routine)
- [docs/README.md](./docs/README.md) — Context-retrieval hub & status summary
- [docs/architecture.md](./docs/architecture.md) — System architecture, routing policy, and SQLite data model
- [docs/progress.md](./docs/progress.md) — Implementation milestones (M0–M17) & decision log
- [docs/troubleshooting.md](./docs/troubleshooting.md) — `orp-gateway doctor` & runtime troubleshooting guide
- [ide/roo-code-setup.md](./ide/roo-code-setup.md) — VS Code (Roo Code + Continue + MCP) setup kit
- [ide/opencode-setup.md](./ide/opencode-setup.md) — OpenCode (`opencode.json`) & Codex CLI (`/v1/responses`) setup
- [ide/hermes-agent-setup.md](./ide/hermes-agent-setup.md) — Hermes Agent autonomous harness integration
- [CHANGELOG.md](./CHANGELOG.md) — Release & change history
- [CONTRIBUTING.md](./CONTRIBUTING.md) — Contributor workflow & CI requirements
- [SECURITY.md](./SECURITY.md) — Security model & private vulnerability reporting
- [LICENSE](./LICENSE) — MIT License
