# Changelog

All notable changes to **ORP Gateway** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.7.2] - 2026-12-23

### Fixed & Added
- **Custom Provider `.env` Auto-Load (`src/config.py`, `src/gateway.py`, `tests/test_custom_providers_env.py`, PR #30):** Added `load_env_into_environ()` so dynamic `ORP_PROVIDER_*_KEY` entries in `.env` are populated into `os.environ` at startup (`serve`, `launchd`, `systemd`) without overriding explicit process environment variables.
- **CLI `--debug` / `--verbose` Diagnostics (`src/cli.py`, `tests/test_cli.py`, `README.md`, PR #31):** Added `--debug` / `--verbose` (`ORP_DEBUG=1`) secret-free startup diagnostics and debug logging on `orp-gateway serve`, plus `.env` auto-load before `uvicorn.run`.

## [0.7.1] - 2026-12-20

### Security & Hardening
- **Phase 13 Limits & Model Snapshot (`src/gateway.py`, `tests/test_hardening_limits.py`, `docs/model-updates.md`, PR #29):** Added streamed request-body size enforcement (`_read_json_body`) even when `Content-Length` is absent, extended RPM rate limiting to `/v1/messages`, `/v1/responses`, and `/api/actions/*`, and updated `docs/model-updates.md`.

## [0.7.0] - 2026-12-18

### Added
- **OTel Phase 1 — GenAI Logical-Operation Spans (`src/otel.py`, `src/gateway.py`, `src/config.py`, `docs/otel-phase1-spec.md`, `tests/test_otel_phase1.py`, PR #18):** API-only OpenTelemetry instrumentation: one non-streaming logical CLIENT span around the OpenRouter primary/retry sequence with GenAI semantic attributes (pinned `v0.1.0` + core `v1.45.0`), sanitized `error.type` allowlist, token breakdowns without double-counting, and guarded lifecycle (no automatic exception recording/ending, explicit context restoration). Optional extra `orp-gateway[otel]` (`opentelemetry-api>=1.46`, off by default via `ORP_OTEL_ENABLED`); the SDK is a dev-only test dependency and production keeps no SDK — an embedder-configured SDK/exporter is required for export (`150` pytest passed, `ruff` clean, live OTLP + OpenRouter smoke-tested).
- **Budget & Cooldown-Aware MCP Recommendation (`src/mcp_server.py`, `tests/test_mcp_server.py`):** Added `orp_recommend_model(task, budget)` combining remaining monthly SQLite budget, Master Brain rankings, and live `model_cooldown` health (`104` pytest passed).
- **1-Command IDE Auto-Config & `--version` (`src/cli.py`, `tests/test_cli_connect.py`):** Added `orp-gateway connect <opencode|claude|cursor|continue> [--port 4000] [--dry-run]` with automatic `.bak` backups before merging existing configs, plus `-V` / `--version`.

### Fixed & Changed
- **Stateless GitHub Token Redaction (`src/secret_guard.py`, `tests/test_anthropic_and_secrets.py`, PR #19):** Updated GitHub token redaction pattern to `\bgh[pousr]_[A-Za-z0-9._-]{20,}\b` so ~520-character stateless JWT-structured `ghs_` installation tokens (containing dots and hyphens) are redacted in full without overmatching ordinary text.
- **CI Workflow Deduplication (`.github/workflows/ci.yml`, PR #20):** Restricted push-triggered CI to `main` so feature branches run PR checks once without duplicate `macos-latest` runner contention.
- **Smart Routes (`#profiles`) Redesign (`web/src/components/views/ProfilesView.tsx`):** Added a 3-card KPI summary strip (`Active Route Aliases`, `Fallback Protected`, `Prompt Caching`), search bar, `Cards | Table` view switcher, and route cards displaying `Primary` → `Fallbacks` chains, `Prompt Cache` badges, and token caps.
- **Manual `Disconnect` Persistence (`web/src/lib/GatewayContext.tsx`):** Fixed `refreshAll()` falling back to `/api/local-session` `.env` auto-connect after a manual `Disconnect` (`orp_manual_disconnect=1` in `localStorage`).
- **UI & Scroll Polish (`web/src/index.css`, `web/src/components/ui/dotted-meter.tsx`):** Locked `html, body` background/foreground to `var(--background)` / `var(--foreground)` with `overscroll-behavior: none` and `overflow-x: clip`, and upgraded `DottedMeter` from dot pills to sleek `h-2` precision progress bars.

## [0.6.1] - 2026-12-13

### Added
- **Platform Overview (`#home`) Interactive Pipeline Tour (`OverviewView.tsx`, `App.tsx`, `HelpDialog.tsx`):** Added an interactive 4-node Local Routing Pipeline tour (`IDE & CLI Clients -> ORP Guard & Cap -> Master Brain -> Smart Routes`) with live monthly spend badge and 6-card feature hub for 1-click navigation.
- **Top-Bar `Disconnect` Button (`App.tsx`, `GatewayContext.tsx`):** Added a 1-click `Disconnect` (`LogOut`) button next to `API Key Set` that clears the stored `GATEWAY_API_KEY` and pauses loopback `/api/local-session` auto-connect via `sessionStorage` until the user clicks `Connect` again.
- **Updated UI Documentation (`web/README.md`):** Documented `OverviewView.tsx`, the 5-Model Trading Chart, sticky-sidebar `ModelDetailPage`, global Light/Dark CSS theme tokens, divider-free `PageHeader`, and sidebar `IDE Setup`.

## [0.6.0] - 2026-12-13

### Added
- **De-Boxed Sidebar IDE Setup & Refined `PageHeader` (`ConnectGuide.tsx`, `page-header.tsx`):** Converted **IDE Setup** into an equal-height 2-column sidebar cockpit with `CLI & Daemon` (`orp-gateway setup` + `orp-cloud` CLI) and `Cursor · Antigravity · MCP` guides, and removed the redundant bottom divider from `PageHeader`.
- **1-Command `gh`-Style `orp-gateway setup` (`src/cli.py`, `tests/test_clean_acceptance.py`):** Configures `~/.config/orp-gateway/.env` (`0600`) when run outside a cloned repo and installs/starts the OS background daemon (`launchd` / `systemd` / Task Scheduler) so users can close the terminal immediately (`102` pytest passed).
- **`:free` Tier Hardening (`src/gateway.py`, `tests/test_gateway.py`):** Added `429` to `_TRANSIENT_STATUS_CODES` for immediate cooldown & failover, auto-populated `router/free` fallbacks from Master Brain's top `:free` models, and enriched OpenRouter `404` data-policy errors with an actionable `orp_hint` (`https://openrouter.ai/settings/privacy`).
- **Playwright E2E Regression Suite (`web/e2e/regressions.spec.ts`, `web/playwright.config.ts`):** Added live headless Chromium tests covering `/api/master-brain/endpoints` (zero `404`s), Theme Preset `--primary` updates, `ModelDetailPage` ScrollSpy & `:nitro`/`:floor`, `Workspaces` vs. `Isolated Worktrees`, and `Doctor & Logs` (`5` passed).
- **Sticky-Sidebar `ModelDetailPage` & Full Semantic Theme Sweep (`ModelDetailPage.tsx`, `index.css`, `App.tsx`, `ChatView.tsx`, `TopModelInspector.tsx`, `FinOpsOverview.tsx`, `ConnectGuide.tsx`):** Replaced the tabbed model page with a classic 2-column sticky-sidebar editorial cockpit (`IntersectionObserver` ScrollSpy + pinned `:nitro`/`:floor` economics) and replaced hardcoded `emerald-*`/`#10b981` accents with `var(--primary)` across all views (`12` Vitest + `oxlint` `0` warnings).
- **OpenRouter-Style Individual Model Tabs & Live 30m Endpoint Telemetry (`ModelDetailPage.tsx`, `src/master_brain.py`, `web/src/lib/api.ts`, `tests/test_e2e_bundle.py`):** Structured `ModelDetailPage` into 4 OpenRouter-style sub-tabs (`Overview`, `Providers`, `Telemetry`, `API & Code`), added `:nitro` / `:floor` quick-launch chat routing buttons, added live 30m `Uptime`, `Latency`, and `Throughput` columns from OpenRouter's `/endpoints` API, added copy-ready `cURL` and `Python OpenAI SDK` snippets, and added a compiled-bundle regression test verifying `/api/master-brain/endpoints` does not `404` (`12` Vitest + `99` pytest passed).
- **Individual Model Page Aesthetics (`ModelDetailPage.tsx`):** Upgraded `Weighted Score Breakdown` from plain progress bars to the interactive **Dotted-Matrix Battery & 4-Factor Radar** SVG charts (`lg:col-span-7`) paired with **Gateway Telemetry & Verification** (`lg:col-span-5`, equal-height `items-stretch`) and cleaned Markdown syntax from model descriptions.
- **5-Model Trading Comparison Chart, Hover Highlighting & Equal-Height Split (`TopModelInspector.tsx`, `CatalogBrainView.tsx`):** Added a multi-series **Trading Chart** (default in right panel) plotting all 5 Top models simultaneously across `Paper Prior`, `Reliability`, `Capabilities`, and `Cost Eff.`, synced left-list hover (`hoveredModelId`) to highlight the hovered curve + live delta preview, and stretched both left & right halves (`items-stretch` + `flex-1` + `h-full`) to identical height (`12` Vitest + `99` pytest passed).

## [0.5.5] - 2026-12-12

### Added
- **Always-On Top Picks Cockpit, Right-Half Compare & Live Provider Endpoints (`src/master_brain.py`, `src/gateway.py`, `TopModelInspector.tsx`, `CatalogBrainView.tsx`, `ModelDetailPage.tsx`):** Made `#1` auto-selected by default on `#brain/top` (with mobile `#1`–`#5` rank pills), added an **`Inspect` | `Compare Top N`** switcher inside the right panel, and added `GET /api/master-brain/endpoints` (5-min TTL cache) to display live OpenRouter upstream hosting providers, quantization, and per-provider pricing on both `TopModelInspector` and `ModelDetailPage` (`99` pytest + `11` Vitest passed).
- **Zero-Clone `uv tool install` Support & Clean-Machine Acceptance (`src/cli.py`, `tests/test_clean_acceptance.py`, `README.md`):** Added built-in `.env` template fallback in `cmd_init` so `orp-gateway init` works from any working directory after `uv tool install`, verified `uv build` wheel/sdist, and added `test_clean_machine_init_doctor_and_health` (`98` pytest passed).

## [0.5.4] - 2026-12-12

### Added
- **Full-Stack Compiled UI Bundle E2E Test (`tests/test_e2e_bundle.py`):** Verifies `GET /` serves the compiled React SPA, `/assets/*` returns `200` with `immutable` cache headers, `/health` is `ok`, and `/api/*` enforces Bearer auth + `no-store` (`97` pytest + `11` Vitest passed).

### Added
- **Request Log What-If Cost Simulator (`FinOpsLedger.tsx`):** Added a per-row `Calculator` action in **Usage & Budget → Request Log** that compares the logged request's exact input/output tokens against Top Code & Free models in `$ USD` / `₹ INR` (`FinOpsLedger.test.tsx`, `11` Vitest passed).
- **Release Wheel Workflow (`.github/workflows/release.yml`):** Added automated `v*` GitHub Release workflow that builds `web/`, verifies `ruff` + `pytest`, builds `.whl`/`.tar.gz` via `uv build`, and attaches artifacts to the release.

### Changed
- **Top Picks Top-Split + Bottom-Grid Layout (`CatalogBrainView.tsx`, `TopModelInspector.tsx`):** Moved the selected model's `TopModelInspector` details & graph panel to the **right** (`lg:col-span-7`, `slide-in-from-right-4`) paired with the selected card + `#1`–`#5` quick-switch bar on the **left** (`lg:col-span-5`), placed all unselected models into a balanced **Bottom Section** (`1 → 2 → 4` responsive grid) with zero empty space, and stripped raw Markdown links/formatting from model descriptions.

## [0.5.3] - 2026-12-12

### Added
- **Diagnostics Bundle & FinOps Markdown Report (`src/cli.py`, `FinOpsInsights.tsx`):** Added `orp-gateway doctor --bundle` to export a secret-redacted JSON diagnostics bundle (`data/orp-diagnostics.json`) for issue reporting, plus 1-click **Export Report (.md)** in **Usage & Budget → Analytics** (`96` pytest passed).
- **Workspace-Scoped Spend Attribution (`src/db.py`, `useParallelTasks.ts`, `ChatView.tsx`, `FinOpsInsights.tsx`):** Web Chat now tags requests with the active Workspace name (`X-Orp-Repo`), and `GET /api/analytics/insights` + **Usage & Budget → Analytics** aggregate and display **Workspace / Repo** spend (`95` pytest passed).
- **OpenAI `/v1/responses` Adapter & OpenCode/Codex Setup (`src/responses_adapter.py`, `ide/opencode-setup.md`, `ConnectGuide.tsx`):** Added native `/v1/responses` translation (streaming + `tool_calls`) for **OpenCode** (`opencode.json`) and **Codex CLI**, plus a new **OpenCode · Codex** tab in **IDE Setup** (`94` pytest passed).
- **Top Picks Split Model Inspector (`TopModelInspector.tsx`):** Replaced the bottom graph on `#brain/top` with an animated left-half split inspector (`slide-in-from-left-4`) triggered by clicking any Top-5 model card, displaying full model specs, quick actions, and a toggleable **Dotted-Matrix Battery Charge Chart** + **4-Factor Morphing Radar** against the category Top-5 average (`TopModelInspector.test.tsx`).
- **3-Tier Surface Theme System & Preset Switcher (`index.css`, `page-header.tsx`, `card.tsx`, `App.tsx`):** Separated `--sidebar`, `--background`, `--card`, and `--elevated` surface tokens, added a topbar **Theme Preset** switcher (`Obsidian Emerald`, `Midnight Slate`, `Amber Studio`) alongside Light/Dark mode, de-boxed `PageHeader` into an editorial canvas header, and added top-edge card sheen + translucent glass topbar.

### Changed
- **Individual Model Page (`#brain/model/<slug>`):** Replaced the cramped `ModelDetailDialog` trigger in `CatalogBrainView.tsx` with a full-width, deep-linkable `ModelDetailPage.tsx` (`openModelDetail(slug)`) featuring accessible `Models > All Models > <provider> > <model>` breadcrumbs (no Back button), de-boxed editorial hero header, interactive **Turn Cost Calculator** (`USD`/`INR`), weighted 4-factor score breakdown, **Gateway Telemetry & Verification** (`Verified` / `Run Model Verification`), and **Specifications & Parameters**.

## [0.5.2] - 2026-12-12

### Changed
- **Models Top Picks Cards & Compare Sub-Page:** Rendered `Models → Top Picks` (`#brain/top`) as curated cards (with a `#1 Top Pick` spotlight card) and added `Models → Compare` (`#brain/compare`) with 4 model slot pickers and quick presets.
- **UI/UX Craft & Navigation Hierarchy:** Promoted **IDE Setup** and **Doctor & Logs** to top-level sidebar items with single-open accordion sub-menus, placed **New Chat** + **Recent Chats** in the left sidebar (`Gateway` nav above, `Recent Chats` below), split **Workspaces** and **Isolated Worktrees** into separate dialogs, replaced the Chat header card with a sleek single-row command bar, centered the borderless Chat canvas + unified `rounded-2xl` composer, added workspace-aware starter templates + `EmptyState`, and converted `ModelDetailDialog` to a two-pane sidebar modal.

## [0.5.1] - 2026-12-12

### Added
- **Hermes Agent Chat Runner (`src/hermes_bridge.py`, `src/routes_hermes.py`):** Added `GET /api/hermes/status` and `POST /api/hermes/run` (SSE) plus the **Runner** (`Direct Chat` / `Hermes Agent`) selector in **Chat**, scoped to the active Workspace/Worktree with `OPENROUTER_API_KEY` stripped from child env (`92` Python + `6` Vitest passed).

### Changed
- **Two-Pane Settings & Plain-English Navigation:** Switched `SettingsDialog.tsx` to a vertical sidebar modal, renamed sidebar sections to **Chat**, **Usage & Budget** (`Overview`, `Request Log`, `Analytics`), **Models** (`Top Picks`, `All Models`), **Smart Routes** (`Route Rules`, `Model Testing`), and **Setup & Health** (`IDE Setup`, `Doctor & Logs`), and synced `⌘K` + `HelpDialog`.

## [0.5.0] - 2026-12-12

### Added
- **v0.4.0-a:** Penny-accurate FinOps Request Spend Ledger (`generation_id`, 1–2 month retention, CSV/JSON export, row delete/prune without resetting `budget_state`), `$ USD` / `₹ INR` currency toggle across FinOps tables, and bounded Multi-Chat persistence (`MAX_CHAT_SESSIONS=25`, Markdown/JSON export, delete).
- **v0.4.0-b & v0.5.0:** Master Brain Model Intelligence (`src/master_brain.py`, `orp-gateway brain`, `/api/master-brain*`) and **Model Brain** Web UI tab with categorized catalog (`code`, `chat`, `image`, `audio`, `video`, `free`), coding levels, USD/INR per-1M pricing, Best Free Models (`$0`) ranking, and urgent live OpenRouter refresh.
- **Parallel UX & Governance:** App-level parallel multi-stream chat manager (`useParallelTasks.ts`), `X-Orp-Task-Id` chat-to-worktree binding, **In-App Notification Center** + running-jobs pill, and open-source governance (`LICENSE` MIT, `CONTRIBUTING.md`, `SECURITY.md`).
- **Workspace Context, Auto-Connect & Brand Polish:** Same-origin loopback `.env` auto-connect (`GET /api/local-session`), read-only `@File` / `@Git Diff` / `@GitHub` Web Chat context chips (`src/context_tools.py`), Active Model USD/INR price strip, **Use in Chat** from Model Brain, custom **ORP Gateway** routing-prism SVG logo & `/favicon.svg`, collapsible `Key Set` header control, and `h-dvh` responsive layout.
- **Claude Code & Secret Firewall:** Native Anthropic `/v1/messages` adapter (`src/anthropic_adapter.py`, streaming + `tool_use` + `x-api-key`) for **Claude Code**, plus default-on **Outbound Secret-Redaction Firewall** (`src/secret_guard.py`, `REDACT_OUTBOUND_SECRETS=True`) blocking accidental `sk-`, `ghp_`, `AKIA`, and PEM private key leaks.
- **Live Budget Caps & IDE Workspace Interop:** Live `GET/PUT /api/budget` + FinOps **Budget** dialog (`Starter`/`Solo`/`Pro`/`Team` presets, OpenRouter key limit check) + `orp-gateway budget` CLI; bidirectional VS Code & Antigravity `.code-workspace` Import/Export (`/api/workspace*`), inline `@` mention autocomplete, and auto-detected `Rules: AGENTS.md` toggle.
- **UI/UX & Core Performance Pack:** `GatewayContext` + `ErrorBoundary` + hash tab routing, offline `Inter Variable` + `JetBrains Mono Variable` fonts, adaptive Light/Dark Emerald palette, model-aware File & Vision Image uploads, smart `.md` long-paste folding, `GZipMiddleware`, immutable `/assets/` cache, SQLite request indexes, `React.lazy` tab splitting, and `React.memo` chat bubbles (`70 passed`).
- **Settings Dialog & Model Intelligence Modals:** Added top-bar **Settings** dialog (`⌘,` / `Ctrl+,`) backed by `GET/PUT /api/settings` (General, Budget & Retention, Guardrails, Write-Only Masked Keys), plus **Model Brain** **Eye** details modal (`description`, `max_completion_tokens`, `cache_read` pricing, tokenizer, local SQLite telemetry) and **2–4 Model Side-by-Side Comparison** (`74 passed`).
- **Harness Optimization & Resilience Pack:** Added `src/harness_opt.py` (`stabilize_cache_prefix`, `compact_stale_tool_messages`, `ModelCooldownTracker`), multi-turn utility cascade in `src/router.py`, Pre-Flight Cost & Value Hint in `ChatView.tsx`, optional local `$0` Ollama / LM Studio fallback (`OLLAMA_BASE_URL`) for `fast`/`autocomplete`, **`$0` Free-Model Prompt Optimizer** (`POST /api/chat/optimize-prompt` + `PromptOptimizeDialog.tsx` with editable preview, clarifying questions, and Confirm & Send), **built-in stdio MCP server (`orp-gateway mcp`)** exposing budget/Top-5/worktree tools, **Searchable Override Slug** (Found/Profile/Not-Found states + live catalog autocomplete), **Multi-Repo Workspace Selector** (real repo names + git branches + `POST /api/workspace/folders`), and `web/` Vitest suite.
- **3-Sub-Page FinOps & First-Class Workspaces:** Split `FinOpsView.tsx` into `FinOpsOverview.tsx`, `FinOpsLedger.tsx`, and `FinOpsInsights.tsx` with expandable **FinOps Spend** sidebar sub-menu (`#spend/overview`, `#spend/ledger`, `#spend/insights`), and replaced forced `BASE_DIR` default with `data/workspaces.json` (`No Workspace` default + Create/Switch/Detach/Import/Export Workspaces).
- **Custom AI Providers (`custom:<provider>/<model>`):** Added `src/custom_providers.py`, `GET/POST/DELETE /api/providers` (write-only keys in `.env`), Settings UI, and Chat Model selector group.
- **Custom MCP Servers (`mcpServers` Registry):** Added `src/mcp_registry.py`, `/api/mcp-servers*` (form + `mcpServers` JSON import, `Inspect` tool discovery, FinOps schema-token overhead meter), and **Settings → MCP Servers** tab.
- **Live Editable & Promotable Profiles:** Added `PUT /api/profiles/{role}` and `POST /api/profiles/auto-pick` (`src/config.py`, `src/gateway.py`), live Profile Editor + plain-English copy in `ProfilesView.tsx`, and 1-click **Set for Profile** in `ModelDetailDialog.tsx` & Model Verification rows (`89` Python + `6` Vitest passed).
- **Navigation & Sidebar Sub-Menu Polish:** Standardized sidebar and header naming (`Chat`, `FinOps`, `Models`, `Routing Profiles`, `Connect & Logs`), split `Connect & Logs` into **Setup Guide** (`#ide/setup`) and **Diagnostics & Logs** (`#ide/logs`), and added collapsible `ChevronRight`/`ChevronDown` sub-menu indicators (`aria-expanded`).

### Changed
- Renamed project, package, CLI (`orp-gateway`), `X-Orp-*` headers, `orpkey-` key prefix, OS service identifiers, Web UI titles (`ORP Gateway`), and repository references from `ops-router` to `orp-gateway`.
- Consolidated `Parallel Tasks` into **Chat Playground** (`Workspace` modal) and renamed `Guard & IDE` → **Connect & Guard** (visual SVG flow + 5-client tabs including **Claude Code**).

## [0.3.0] - 2026-12-11

### Added
- **Pro `shadcn/ui` Web Cockpit (`web/` → `src/ui/dist/`):** Rebuilt the Web UI with `Vite + React + TypeScript + Tailwind CSS v4 + shadcn/ui` primitives (collapsible sidebar, `Ctrl+K` command palette, Dark/Light Zinc theme toggle, Markdown chat with starter cards, 14-day FinOps chart, Smoke Gate, Guard & IDE, and Parallel Workspaces) served directly by FastAPI on `127.0.0.1:4000`.
- **Visual User Guide ([docs/user-guide.md](./docs/user-guide.md)):** End-to-end guide with Mermaid architecture, profile-selection, and guardrail diagrams.
- **M8:** 14-day Daily FinOps Analytics (`db.get_daily_analytics`, `GET /api/analytics/daily`, SVG bar chart in Web UI), Daily Telegram Digest (`orp-gateway digest [--send]`, `POST /api/actions/daily-digest`), and ParaDev-style Parallel Git Worktree Orchestrator (`src/worktrees.py`, `orp-gateway worktree`, `/api/worktrees*`, Web UI **Parallel Workspaces** tab with test-gated merge).
- `GET /api/free-models` endpoint + Web UI **Free Models (\$0 Chat Only)** selector & table, with strict HTTP `400` block on agentic `tools` workflows using `:free` models.
- Live OpenRouter `/api/v1/key` billing reconciliation (`orp-gateway spend --live`, `GET /api/spend?live=true`, Web UI **Sync OpenRouter Balance** button).
- One-way deduplicated Telegram alerts (`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, `alert_events` table, `POST /api/actions/test-telegram`) for \$10 soft alert, \$15 hard cap, and loop halts.
- SQLite `PRAGMA busy_timeout=5000` and `try/finally` SSE stream telemetry recording on client disconnects.

### Maintenance Chores
- **Weekly/Monthly:** Run `orp-gateway sync-models`, review `config/profiles.yaml` diff, run `orp-gateway smoke-test` on any new primary/fallback models, and merge via PR.

## [0.2.0] - 2026-12-11

### Added
- Web UI action controls (`GET /api/doctor`, `POST /api/actions/sync-models`, `POST /api/actions/smoke-test`, and live UCB1 Bandit rankings table in `src/ui/index.html`).
- **M1c:** Reproducible `.devcontainer/devcontainer.json`, `.dockerignore`, non-root `Dockerfile`, and `compose.yaml` bound strictly to `127.0.0.1:4000:4000`.

### Fixed & Improved
- Streaming (`stream: true`) `502`/`503`/`504` fallback retry to `fallbacks[0]` with SQLite `fallback_used=1` tracking.
- Safe non-JSON upstream error handling (`_safe_json_error`) preventing crashes on HTML error pages.
- Shared `httpx.AsyncClient` connection pooling via FastAPI `lifespan` and `X-Request-Id` response headers.

## [0.1.0] - 2026-12-11

### Added
- **M1a:** Gateway core (`src/gateway.py`, `src/config.py`, `config/profiles.yaml`), static per-profile parameter normalization, hermetic `tests/conftest.py` socket guard, and mocked SSE `tool_calls` + `include_usage` tests.
- **M7:** Pure-Python UCB1 outcome-feedback scorer (`src/bandit.py`), `orp-gateway rank` CLI, `GET /api/bandit`, and `ide/hermes-agent-setup.md`.
- **M6:** Embedded local Web UI (`http://127.0.0.1:4000/`, `src/ui/index.html`) with SSE Chat Playground, FinOps spend gauge, profile/smoke-run viewer, IDE connect snippets, and authenticated `/api/spend`, `/api/events`, `/api/profiles` endpoints.
- **M5:** GitHub remote workflow templates (`.github/ISSUE_TEMPLATE/agent-task.yml`, `.github/pull_request_template.md`, `CODEOWNERS`, `dependabot.yml`) and `orp-gateway update` tagged-release updater with test-gated rollback (`src/update.py`).
- **M4:** VS Code IDE + lean MCP config kit (`ide/`), cross-platform `orp-gateway service install|uninstall` (`src/service.py`), and `docs/troubleshooting.md`.
- **M3:** Model discovery & diff pipeline (`src/sync_models.py`, `orp-gateway sync-models`) with `supported_parameters` filtering, `docs/model-updates.md` report, safe `--apply`, and 4-case `orp-gateway smoke-test` promotion gate (`src/smoke_test.py`, SQLite `smoke_runs`).
- **M2c:** Ephemeral `cache_control` prompt-caching injection for `plan`/`coding`/`reasoning` system messages, OpenRouter `route: "fallback"` + transient `502`/`503`/`504` gateway retry, and non-free fallback invariants.
- **M2b:** Zero-cost `router/auto` heuristic (`src/router.py`) and hash-based loop guard (`src/loop_guard.py`) with `loop_events` SQLite logging, one-time `router/reasoning` escalation, and budget-aware halt.
- **M2a:** Embedded SQLite (WAL mode) FinOps store (`src/db.py`) with 5 tables, metadata-only request logging, `cached_tokens` accounting, `X-Orp-*` request tagging, pre-request `budget_state` enforcement (\$10 escalation buffer / \$15 hard cap), and `orp-gateway spend` CLI.
- **M1b:** `pyproject.toml` (Python `>=3.11`), `uv.lock`, `.python-version` (`3.13`), cross-platform `orp-gateway` CLI (`init`, `serve`, `doctor`), `platformdirs` data/log paths, `.gitattributes`, `.editorconfig`, `.pre-commit-config.yaml` (`ruff` `0.17.7` + `gitleaks`), and 3-OS GitHub Actions CI matrix + `secret-scan`.
- Project documentation (`README.md`, `docs/README.md`, `docs/architecture.md`, `docs/progress.md`) and Antigravity rules/workflows (`AGENTS.md`, `.agents/`).

### Maintenance Chores
- **Weekly/Monthly:** Run `orp-gateway sync-models`, review `config/profiles.yaml` diff, run `orp-gateway smoke-test` on any new primary/fallback models, and merge via PR.
