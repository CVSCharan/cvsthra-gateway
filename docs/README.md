# CVSTHRA Gateway — Documentation Index

> **Purpose:** Central context-retrieval index for **CVSTHRA Gateway** — a local-first, cross-platform AI smart-routing gateway (`127.0.0.1:4000`) with an embedded local Web UI (`/`) and IDE/agent integration (`/v1`).

---

## 1. System Summary

- **Gateway & Embedded Web UI (`http://127.0.0.1:4000`):** FastAPI service exposing OpenAI-compatible `/v1/models` & `/v1/chat/completions` and Anthropic-compatible `/v1/messages` (for **Claude Code**, SSE `tool_use` + `include_usage` + `generation_id`) alongside the local Web UI (`/`, `/favicon.svg`, `/api/local-session`, `/api/spend`, `/api/budget`, `/api/ledger*`, `/api/chats*`, `/api/workspace*`, `/api/context/*`, `/api/analytics/*`, `/api/master-brain*`, `/api/events`, `/api/profiles`, `/api/bandit`, `/api/worktrees`).
- **VS Code + MCP + Harness Layer (`ide/`):** Ready-to-use setup for **Roo Code / Cline** (Architect → `router/plan`, Code → `router/coding`), **Continue** (`router/autocomplete`), lean **MCPs** (Context7 + Git), and `NousResearch/hermes-agent`.
- **FinOps, Billing Alerts & Safety Guardrails (`src/db.py`, `src/alerts.py`, `src/loop_guard.py`):** Embedded SQLite (WAL, `PRAGMA busy_timeout=5000`, metadata-only FinOps) tracking 9 tables (`requests`, `loop_events`, `budget_state`, `catalog_snapshots`, `profile_history`, `smoke_runs`, `alert_events`, `chat_sessions`, `chat_messages`), \$15/month cap (\$10 buffer), `$ USD` / `₹ INR` conversion, 1–2 month Request Spend Ledger (CSV/JSON export + prune), live OpenRouter `/api/v1/key` sync, one-way Telegram alerts/daily digest, and hash-based loop detection.
- **Master Brain, Context, Worktrees & Model Lifecycle (`src/master_brain.py`, `src/context_tools.py`, `src/worktrees.py`, `src/sync_models.py`, `src/smoke_test.py`, `src/bandit.py`):** Categorized catalog (`code`, `chat`, `image`, `audio`, `video`, `free`) with weighted Top-5 picks, read-only `@File` / `@Git Diff` / `@GitHub` chat context attachments, ParaDev-style `.worktrees/<task>` isolation with test-gated merge, OpenRouter catalog diffing, 4-case smoke-test promotion gate, and UCB1 outcome ranking.

---

## 2. Documentation Map

| Document | Purpose |
| :--- | :--- |
| [../README.md](../README.md) | Quickstart (<5 min), CLI reference, Web UI, profiles, and repo layout. |
| [user-guide.md](./user-guide.md) | Visual end-to-end user guide (architecture diagrams, Web UI, VS Code, guardrails, daily routine). |
| [architecture.md](./architecture.md) | System diagram, role-based routing, `router/auto` rules, guardrails, and SQLite schema. |
| [progress.md](./progress.md) | Milestone tracker (M0–M23), checklists, and decision log. |
| [troubleshooting.md](./troubleshooting.md) | `orp-gateway doctor`-driven diagnostics and runtime fixes. |
| [otel-phase1-spec.md](./otel-phase1-spec.md) | Rev 7 GenAI OTel Phase 1 spec (implemented in `28f0591` on `feat/gateway-otel-phase1`, PR #18; §16 implementation record). |
| [../ide/roo-code-setup.md](../ide/roo-code-setup.md) | VS Code (Roo Code + Continue + lean MCP) configuration guide. |
| [../ide/hermes-agent-setup.md](../ide/hermes-agent-setup.md) | Hermes Agent external harness integration guide. |
| [../AGENTS.md](../AGENTS.md) | Agent rules, non-negotiables, and two-lane GitHub workflow. |
| [../CHANGELOG.md](../CHANGELOG.md) | Versioned change history across milestones. |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Contributor workflow, CI gates, and hermetic test guidelines. |
| [../SECURITY.md](../SECURITY.md) | Loopback-only security model and private vulnerability reporting. |
| [phase-1a-spec.md](./phase-1a-spec.md) | Phase 1A Contracts, Security, Provider Intelligence & Meta Router spec (`v0.8.0`). |
| [adr-unknown-cost-reconciliation.md](./adr-unknown-cost-reconciliation.md) | ADR for conservative ambiguous-execution holds & Schema v3 `unknown_cost` reconciliation. |
| [../engineering/capability-manifest.yaml](../engineering/capability-manifest.yaml) | Pinned ECC skills, advisory agents, and security scanner manifest (`88e768f`). |
| [../LICENSE](../LICENSE) | MIT License. |

---

## 3. Current Status

- **Implemented (`v0.7.2` on `main`, OTel Phase 1 & Phase 13 Hardening complete):** Full local cockpit (`Overview`, `Chat`, `Usage & Budget`, `Models`, `Smart Routes`, `IDE Setup`, `Doctor & Logs`), Anthropic `/v1/messages` & OpenAI `/v1/responses` adapters, known-pattern outbound secret redaction (`src/secret_guard.py`), Master Brain Top-5 + UCB1 outcome feedback, `stdio` MCP server (`orp-gateway mcp` including `orp_recommend_model`), `orp-gateway setup`, `orp-gateway connect <ide>`, Hermes Agent runner, isolated `.worktrees/`, `.env` dynamic provider key auto-load, `--debug` CLI diagnostics, and API-only GenAI OTel spans (`src/otel.py`; optional `orp-gateway[otel]` extra, off by default — embedder SDK required for export).
- **Verification Status:** `main` @ `1d304ee` (PR #35 Contracts/Security + PR #41 Provider Intelligence merged); Draft PR #42 (`feat/phase-1a-pr3-meta-router` @ `ac592e4`) implements Meta Router, `free_only` enforcement, SSRF destination validation, conservative ambiguous-execution holds, and SQLite WAL init hardening: **205 hermetic Python tests** (`pytest`) + **12 Vitest frontend tests** passing, `ruff` clean, `oxlint` **0 warnings / 0 errors**, `vite build` (`src/ui/dist/`), ECC supply-chain IOC scan (279 files), and `gitleaks` (`0` leaks in `origin/main..HEAD`). Remote CI on `ac592e4` is pending; PR #42 remains in **HOLD** awaiting CI + release authorization.
- **Architectural Boundary & Ecosystem Roadmap:** `cvsthra-gateway` remains local-first (SQLite + IDE/Hermes harness); multi-tenant BYOK, Neon Postgres RLS, and cloud job orchestration live in the companion repo [`cvsthra-cloud`](https://github.com/CVSCharan/cvsthra-cloud). See `cvsthra-cloud/docs/architecture/ecosystem-architecture.md` and `docs/progress.md` (Phase 15) for the Phase 1B cross-surface integration roadmap.
- **Open Validation:** 1-week real-world spend test in `docs/progress.md`.
