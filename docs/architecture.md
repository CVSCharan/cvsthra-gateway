# ORP Gateway — System Architecture

> **Role Perspective:** Principal AI Developer-Tooling & Platform Architect  
> **Target:** Cross-platform ("clone, 3 commands, running in <5 minutes" on Windows, macOS, and Linux via `uv` + `orp-gateway` CLI).  
> **Principle:** Combine open-source IDE coding agents + MCP with a local cost-aware OpenRouter routing gateway.

---

## 1. Architecture Overview

```
+-------------------------------------------------------------------+
|  Clients                                                          |
|  - VS Code: Roo Code / Cline (edits) + Continue (autocomplete)    |
|  - Embedded Web UI: http://127.0.0.1:4000/ (Chat + FinOps UI)     |
+----------------+--------------------------------+-----------------+
                 | HTTP (/v1 & /api/*)            | MCP (stdio / SSE)
                 v                                v
+--------------------------------+   +------------------------------+
|  Local Smart Router Gateway    |   |  MCP Tooling Layer           |
|  (http://127.0.0.1:4000)       |   |  - Context7 (live docs)      |
|  - /v1/* (OpenAI-compatible)   |   |  - Git MCP                   |
|  - / & /api/* (Embedded Web UI)|   |  - Built-in workspace tools  |
|    * router/reasoning          |   +------------------------------+
|    * router/free               |
|  - Prompt Caching + Guardrails |
|  - Local Spend & Token Logger  |
+----------------+---------------+
                 |
                 v
+-------------------------------------------------------------------+
|  Upstream Models                                                  |
|  - OpenRouter (openrouter/auto-code, openrouter/free, pinned      |
|    coding/reasoning models with provider.sort: "price")           |
|  - Optional Local Ollama ($0 FIM autocomplete / offline tasks)    |
+-------------------------------------------------------------------+
                 ^
                 |
+-------------------------------------------------------------------+
|  Model Discovery & Update Pipeline (sync_models.py)               |
|  - GET https://openrouter.ai/api/v1/models                        |
|  - Diffs new models, price drops, free tier, & deprecations       |
+-------------------------------------------------------------------+
```

---

## 2. Industry Best Practices for a Local AI Coding Gateway

### A. Accuracy-First, Loop-Free Workload Splitting
Cheap or weak models often fail diffs and trigger multi-turn retry loops—burning **more** tokens and time than a strong model succeeding on the first pass. Our routing prioritizes **first-pass productivity** over raw per-token cheapness:

| Coding Role | Gateway Profile | Model Strategy | Why |
| :--- | :--- | :--- | :--- |
| **Tab Autocomplete (FIM)** | `router/autocomplete` | Fast FIM model (local 7B+ coder or fast cloud Flash) | Low-latency single-line/block completion only; never used for multi-file logic. |
| **Low-Cost Utility** | `router/fast` | `openrouter/free` or Flash-tier | Strictly for commit messages, log summaries, regex, and simple Q&A—**never** for complex edits. |
| **Architect / Planning** | `router/plan` | **Vetted Frontier / Reasoning Model** | Gets the architecture right once so implementation doesn't require repeated revisions. |
| **Multi-File Code Edits** | `router/coding` | **Vetted High-Weight Coding Model** (`openrouter/auto-code` with `allowed_models` whitelist) | High diff/tool-call accuracy minimizes retry loops and wasted revision cycles. |
| **Hard Debugging / Escalation** | `router/reasoning` | **Top Frontier Reasoning Model** (capped `max_tokens`) | Automatically or manually triggered if a task stalls, breaking loops immediately. |
| **Zero-Cost Sandbox** | `router/free` | `openrouter/free` | \$0 experiments and non-critical text tasks (up to 1,000 req/day with \$10+ credit balance). |
| **Heuristic Auto-Router** | `router/auto` | Zero-cost local rule classifier → delegates to `fast` / `coding` / `reasoning` | Inspects prompt length, code fences, stack traces, and tool definitions (0 extra tokens, <5ms) to pick the right profile when you don't pick one manually. |

### B. MCP (Model Context Protocol) Best Practices
MCP replaces ad-hoc copy-pasting with structured, on-demand tool calls:
1. **Keep Active MCPs Lean (3–5 max):** Every enabled MCP injects tool schemas into the system prompt on *every turn*. Disable unused MCPs to avoid silent token bloat.
2. **Recommended Core MCPs:**
   - **Context7 MCP:** Fetches up-to-date library/framework docs on demand (prevents hallucinated APIs).
   - **Filesystem / Ripgrep (built into Roo/Cline):** Fast targeted search instead of reading whole files.
   - **Git MCP:** Clean diff/commit/branch context.
   - **Playwright / Browser MCP (only when doing frontend/UI work):** Toggle off when doing backend work.

### C. Anti-Loop, Reliability & Cost Guardrails
1. **Vetted `allowed_models` Whitelist + Capability Filtering:**
   - Restrict `router/coding` and `openrouter/auto-code` to proven, full-weight coding models that explicitly support `tools` in OpenRouter's `supported_parameters`—blocking weak models or providers that break tool calls/diffs.
2. **Transparent Async SSE Streaming & Parameter Normalization:**
   - Coding agents (Roo Code/Cline) stream incremental `tool_calls` over SSE. The gateway must stream chunks directly without buffering, inject `stream_options: {"include_usage": true}` for accurate cost logging, and strip unsupported parameters per provider to prevent `400 Bad Request` crashes when switching models.
3. **Loop Detection & Auto-Escalation:**
   - Gateway hashes the **last 3 tool calls (name + normalized arguments) and edit diffs** per session/conversation. If the same hash repeats (or 3 consecutive turns fail without progress), the gateway trips a circuit breaker: it **escalates once** to `router/reasoning` or halts with a clear loop-detected message instead of spinning.
4. **Reliability-First Fallbacks (Budget-Aware):**
   - For `coding` and `plan`, prioritize provider reliability/throughput with instant cross-provider fallback to another **smoke-tested** flagship coding model.
   - **Budget-Cap Guard:** With a configurable monthly threshold (e.g. **\$15/month default cap**, **\$10 soft alert**), when local spend reaches the soft alert, log a warning and disable automatic escalation to `router/reasoning`; at 100% of the cap, halt paid routes cleanly before dispatching new requests (pair with an upstream OpenRouter key limit as a second safeguard under concurrency).
5. **Prompt Caching & Context-Size Discipline:**
   - Enable OpenRouter **Prompt Caching** so repeated agent system prompts + MCP schemas cost a fraction of standard input rates.
   - Set a **soft context-budget alert** (e.g., `prompt_tokens > 32k`) to remind you to start a fresh task/checkpoint before context bloat degrades accuracy and spikes cost.
6. **`.clinerules` / `AGENTS.md` + `.clineignore`:**
   - Ignore `node_modules/`, `dist/`, `.venv/`, lockfiles, and build artifacts so the agent never wastes tokens indexing or reading them.
7. **Security & Cross-Platform Ergonomics:**
   - Bind gateway strictly to `127.0.0.1:4000` (including any optional Docker port mapping), require a local `GATEWAY_API_KEY`, and enforce `.gitignore` for `.env`/`logs/`/`data/`/`*.db`.
   - Ship as a single Python package (`pyproject.toml`, `uv.lock`) with one cross-platform CLI (`orp-gateway`: `init`, `serve`, `doctor`, `spend`, `sync-models`, `smoke-test`, `service`)—no OS-only `.ps1`/`.sh`/Makefile scripts.
   - Use `pathlib` for all paths, UTF-8 everywhere, `.gitattributes`/`.editorconfig` (LF line endings), and OS-appropriate data/log directories.
   - Provide a `devcontainer.json` (shared by local VS Code, Jules, and CI) and an optional `Dockerfile` / `compose.yaml`.
   - `orp-gateway doctor` validates Python version, `.env` key, port 4000 availability, OpenRouter reachability, and SQLite DB writability.
   - `orp-gateway service install` generates the native autostart unit per OS (Task Scheduler on Windows, `launchd` on macOS, `systemd` user unit on Linux).
8. **Smoke-Test Gate for Primary & Fallback Models:**
   - Before promoting *any* new primary or fallback model from `sync_models.py` into `router/coding` or `router/plan`, run a quick 4-case smoke test (`tool_call`, `diff_edit`, `json_mode`, `reasoning`) to verify it won't break tool-call formatting or cause loops.
9. **Hard Monthly Cap (Below \$20/mo Subscription Benchmark):**
   - OpenRouter API Key monthly limit (e.g. **\$10–\$15/month**, auto-top-up **off**) + gateway `max_tokens` guardrail + local spend telemetry.

---

## 3. Data Model & Storage (FinOps Telemetry)

- **Primary Store:** Embedded **SQLite** (`data/gateway.db`, WAL mode, git-ignored). Zero network latency, \$0, works offline, and single-file backup.
- **Metadata-Only Privacy Rule:** Log metadata (`role`, `model`, `provider`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `cost`, `latency`, `status`, `fallback_used`), **never** prompt or response bodies (unless an opt-in debug flag with auto-expiry is enabled).

| Table | Holds | Used For |
| :--- | :--- | :--- |
| `requests` | timestamp, session/task id, repo, mode, role, model, provider, prompt/completion/cached tokens, cost, latency, status, fallback used | Cache-aware spend & speed analytics |
| `loop_events` | session id, repeat hash, escalation or halt action | Tuning hash-based loop detection |
| `budget_state` | month, spent, soft and hard thresholds | Pre-request budget enforcement |
| `catalog_snapshots` / `profile_history` | model catalog diffs and applied profile changes | Audit and rollback |
| `smoke_runs` | model, 4 test results, pass/fail, date | Primary & fallback promotion gate |

- **Optional Cloud Sync & Remote Access (Deferred Past M4):**
  - Keep embedded **SQLite** as the sole store for M1–M4; **Supabase/Neon** summary sync, **Telegram bot**, and **Tailscale** are deferred until after the 1-week test. `127.0.0.1`-only binding stays the strict default.
  - **Remote Lane Security:** Cloud agents (e.g., Jules in Phase 5) run on their own quota and **never** receive `OPENROUTER_API_KEY` or real secrets. (If an OpenRouter-backed cloud lane is ever added later, it must use a separate low-cap key triggered only by an owner-applied `agent-ok` label.)

---

## 4. Outcome-Feedback Bandit & External Agent Harnesses (M7)

- **Pure-Python UCB1 Scorer (`src/bandit.py`):** Computes a quality-first reward in `[0.0, 1.0]` from SQLite `requests` and `loop_events` (`success_rate - 0.25 * fallback_rate - 0.40 * loop_rate - cost_penalty`), ranking **only** vetted candidates already defined in `config/profiles.yaml`.
- **Zero Heavy ML Dependencies:** Uses stdlib `math` only (no PyTorch, no weight-training RL). Inspect via `uv run orp-gateway rank` or `GET /api/bandit`.
- **External Harnesses (`ide/hermes-agent-setup.md`):** Open-source harnesses like `NousResearch/hermes-agent` connect to `http://127.0.0.1:4000/v1` with `GATEWAY_API_KEY`, sharing the configured monthly cap and loop guard.

---

## 5. Embedded Web UI & Security Boundary

- **Why Pre-Built `web/` (`Vite + React + Tailwind + shadcn/ui` → `src/ui/dist/`) Served by FastAPI:** Gives genuine `shadcn/ui` components (collapsible sidebar, `Ctrl+K` command palette, Dark/Light Zinc theme, Markdown chat, custom SVG analytics) while keeping `orp-gateway serve` a single `uv`-managed Python process (`127.0.0.1:4000`) with zero Node.js required at runtime. (`src/ui/index.html` remains as an offline fallback.)
- **UI-vs-CLI Boundary:** Read/eval operations (`spend`, `events`, `profiles`, `bandit`, and optional `doctor` / `sync-models` / `smoke-test` triggers) belong in the authenticated UI; secret-writing (`orp-gateway init`) and git-mutating (`orp-gateway update`) commands remain **CLI-only**.
- **Runtime Hardening:** `GET /` enforces `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and XSS-safe DOM rendering (`textContent`); `httpx.AsyncClient` connection pooling and `X-Request-Id` headers are enabled across `/v1/*`.
- **Free Models (`$0` Chat Only):** `GET /api/free-models` lists text-capable `$0` / `:free` models for testing and low-risk chat, while `POST /v1/chat/completions` rejects `:free` requests carrying `tools` with `HTTP 400` so agentic coding workflows stay on vetted models.

---

## 6. Daily FinOps Analytics & Parallel Worktree Orchestration (M8)

- **Daily Analytics & Telegram Digest (`src/db.py`, `src/alerts.py`):** Aggregates daily UTC spend, request counts, cached token share, fallbacks, and loop events (`GET /api/analytics/daily`, `orp-gateway digest [--send]`, `POST /api/actions/daily-digest`) and renders a 14-day SVG bar chart in the Web UI.
- **ParaDev-Style Parallel Worktrees (`src/worktrees.py`):** Isolates concurrent coding tasks in `.worktrees/<task>` on `agent/<task>` branches, correlates per-task FinOps spend via `task_id`, previews diffs (`GET /api/worktrees/{task}/diff`), and runs `pytest` inside the worktree before fast-forward/merging into `main` (`orp-gateway worktree`, Web UI **Workspaces** tab).

---

## 7. FinOps Spend Ledger, Bounded Multi-Chat & Master Brain (`v0.4.0`–`v0.5.0`)

- **Penny-Accurate Request Spend Ledger (`src/db.py`, `src/gateway.py`):** Captures OpenRouter `generation_id` and exact `usage.cost` / `usage.total_cost` per request, exposes paginated filtering (`GET /api/ledger`), CSV/JSON export (`GET /api/ledger/export`), and retention cleanup (`DELETE /api/ledger`) without resetting monthly `budget_state` caps. Supports `$ USD` / `₹ INR` conversion via `USD_INR_RATE`.
- **Bounded Multi-Chat (`chat_sessions` + `chat_messages`):** Persists up to `MAX_CHAT_SESSIONS` (25) and `MAX_MESSAGES_PER_CHAT` (100) in SQLite with auto-pruning, Markdown/JSON export (`GET /api/chats/{id}/export`), and 1-click delete.
- **Master Brain Intelligence (`src/master_brain.py`):** Categorizes live OpenRouter models (`code`, `chat`, `image`, `audio`, `video`, `free`) with inferred levels (`fast`, `standard`, `architect`, `reasoning`), computes weighted Top-5 rankings (`0.35` paper prior + `0.35` local UCB1/smoke reliability + `0.15` capabilities + `0.15` cost efficiency), and caches snapshots (`orp-gateway brain --refresh`, `POST /api/master-brain/refresh`).
