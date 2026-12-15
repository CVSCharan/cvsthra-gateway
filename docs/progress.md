# Implementation Roadmap & Progress Tracker

> **Status:** `ACTIVE / v0.6.1 RELEASED ON main (7d99637 verified: 104 pytest + 12 Vitest + ruff + oxlint; Phase 4 live spend test & Phase 13 hardening remaining)`  
> **Rule:** Update checklists and the decision log as each milestone or operational change lands.

---

## Phase Overview

| Phase | Name | Goal | Status |
| :--- | :--- | :--- | :--- |
| **Phase 0** | Stack & Budget Sign-Off | Confirm VS Code agents, MCP selection, hardware (Ollama vs. cloud-only), and monthly budget cap. | `DONE` |
| **Phase 1** | Cross-Platform Gateway & Packaging | Package `orp-gateway` CLI (`pyproject.toml`, `uv.lock`, `init`, `serve`, `doctor`), OpenRouter proxy (`127.0.0.1:4000/v1`), devcontainer, optional Docker, and 3-OS CI matrix. | `DONE` |
| **Phase 2** | Prompt Caching, Fallbacks & Telemetry | **M2a:** SQLite WAL FinOps (`DONE`). **M2b:** Loop guard & `router/auto` (`DONE`). **M2c:** Prompt caching & fallback chains (`DONE`). | `DONE` |
| **Phase 3** | Model Discovery & Update Pipeline | `orp-gateway sync-models` (`GET /api/v1/models`, `supported_parameters` filtering, diff report, safe `--apply`) + 4-case `orp-gateway smoke-test` gate (`DONE`). | `DONE` |
| **Phase 4** | IDE + MCP Integration | VS Code kit (`ide/`), `orp-gateway service`, `docs/troubleshooting.md` (`DONE`). Pending: 1-week real-world spend test. | `IN PROGRESS` |
| **Phase 5** | GitHub Remote Workflow | `.github/` issue/PR templates, `CODEOWNERS`, Dependabot, and `orp-gateway update` tagged-release pull (`DONE`). Repo settings (labels/branch protection/Jules) configured on GitHub. | `DONE` |
| **Phase 6** | Embedded Local Web UI | `shadcn/ui` + React + Tailwind v4 cockpit (`web/` → `src/ui/dist/`) served at `http://127.0.0.1:4000/` (`DONE`). | `DONE` |
| **Phase 7** | Outcome Bandit & Harness | Pure-Python UCB1 scorer (`src/bandit.py`, `orp-gateway rank`, `/api/bandit`) + `ide/hermes-agent-setup.md` (`DONE`). | `DONE` |
| **Phase 8** | Daily Analytics & Parallel Worktrees | 14-day FinOps rollups + Telegram digest (`orp-gateway digest`, `/api/analytics/daily`) + ParaDev-style `.worktrees/` orchestrator (`src/worktrees.py`, `orp-gateway worktree`, `/api/worktrees`) (`DONE`). | `DONE` |
| **Phase 9** | Spend Ledger, Multi-Chat, Master Brain & Parallel UX | Penny-accurate Request Spend Ledger (`generation_id`, USD/INR, CSV/JSON export, 60d prune), bounded Multi-Chat, **Master Brain** Top-5 ranker (`src/master_brain.py`), `shadcn/ui` refactor, and Parallel Multi-Stream + In-App Notification Center (`DONE`). | `DONE` |
| **Phase 10** | Product Design System, Connect & Guard, Hardening & Multimodal Chat | Unified `<PageHeader />` & polished `<Table />`, visual **Connect & Guard** SVG guide (`ConnectGuide.tsx`), rotating logger + `RATE_LIMIT_RPM` + 2 MB guard + Vite chunk splitting, Radix `<Tooltip>`/`<InfoTip>` audit, and model-aware File/Image uploads + capability pills + Retry (`DONE`). | `DONE` |
| **Phase 11** | Global UI State, Theme Polish, Chat Ergonomics & `.code-workspace` | `GatewayContext` + `USD`/`INR` persistence, hash tab routing, per-view `ErrorBoundary`, 0-warning `oxlint`, Light/Dark Emerald palette + adaptive logo/favicon, `.md` long-paste folding, `/` slash prompts, code-block copy, and bidirectional VS Code / Antigravity `.code-workspace` Import/Export (`DONE`). | `DONE` |
| **Phase 12** | Claude Code Adapter, Secret Firewall & Core Perf Pack | Native Anthropic `/v1/messages` adapter (`src/anthropic_adapter.py`), Outbound Secret-Redaction Firewall (`src/secret_guard.py`), inline `@` autocomplete + `Rules: AGENTS.md`, Model Slug `<InfoTip>`s + Full Catalog Copy/Use, `GZipMiddleware` + `/assets/` cache + SQLite indexes, and `React.lazy` + `React.memo` (`DONE`). | `DONE` |
| **Phase 13** | Security, Concurrency & Version Hardening | Atomic SQLite budget reservations under concurrency, streamed body-size limit + rate limits on `/v1/messages` / `/v1/responses` / compare / smoke-test, single-source version (`pyproject.toml` `0.6.1` ↔ `gateway.py` `0.5.2`), explicit `noindex, nofollow` local UI metadata (`web/index.html`), and deliberate resolution of uncommitted `docs/model-updates.md`. | `PLANNED` |

---

## Detailed Phase Checklists

### Phase 0: Stack & Budget Sign-Off (Done)
- [x] Confirm VS Code agent setup: **Roo Code** (Architect → `router/plan`, Code → `router/coding`, Cline as fallback) + **Continue** (tab autocomplete → `router/autocomplete`).
- [x] Confirm hardware strategy: **Start 100% OpenRouter cloud**; keep upstream abstraction Ollama-ready for later (worth adding Ollama only with 16GB+ RAM or 8GB+ VRAM).
- [x] Confirm target monthly OpenRouter budget cap: **\$15/month hard cap** (OpenRouter key limit with auto-top-up off; **\$10** gateway soft alert, **\$5** hard-stop buffer).
- [x] Create OpenRouter account/API key with \$15/month hard limit and add to `.env` (verified via `orp-gateway doctor --network`: `openrouter_key_set: configured`, `HTTP 200`).

### Phase 1: Cross-Platform Gateway & Packaging (M1a + M1b + M1c Done)
- [x] **M1a:** Fix call-time settings lookup, static per-profile `allow_params`/`deny_params` normalization, hermetic `tests/conftest.py` (socket block + timeout + `MockTransport`), and SSE `tool_calls` + `include_usage` tests.
- [x] **M1b:** Package with `uv` (`pyproject.toml` Python `>=3.11`, `uv.lock`, `.python-version` `3.13`), `orp-gateway` CLI (`init`, `serve`, `doctor`), `.gitattributes`/`.editorconfig`, pre-commit (`ruff` `0.17.7` + `gitleaks`), and 3-OS CI matrix + `secret-scan` (verified green on PR #1).
- [x] **M1c:** Add `.devcontainer/devcontainer.json`, `.dockerignore`, non-root `Dockerfile`, and `compose.yaml` (`127.0.0.1:4000:4000` loopback bind only).

### Phase 2: Prompt Caching, Fallbacks & Telemetry (M2a + M2b + M2c Done)
- [x] **M2a:** Embedded SQLite (WAL mode) with 5-table schema (`requests`, `loop_events`, `budget_state`, `catalog_snapshots`/`profile_history`, `smoke_runs`), metadata-only logging, `cached_tokens` separation, request tags (`session_id`, `task_id`, `repo`, `mode`), pre-request `budget_state` enforcement (\$10 buffer halts `reasoning`/`plan`; \$15 halts all paid routes), and `orp-gateway spend` CLI.
- [x] **M2b:** Hash-based loop detection (last 3 tool calls/edit diffs per session, logging to `loop_events`, escalating once to `router/reasoning` or halting cleanly in the \$10–\$15 buffer) + zero-cost heuristic router for `router/auto` (`src/router.py`).
- [x] **M2c:** OpenRouter prompt-caching markers (`cache_control: {"type": "ephemeral"}` on system prompts) + reliability-first fallback chains (`route: "fallback"` + transient `502`/`503`/`504` gateway retry) across vetted high-weight coding models.

### Phase 3: Model Discovery & Update Pipeline (M3 Done)
- [x] Build `src/sync_models.py` (`orp-gateway sync-models`) to fetch `https://openrouter.ai/api/v1/models?output_modalities=all` and filter by `supported_parameters` (e.g., `tools` support).
- [x] Diff against `catalog_snapshot.json` (new models, price drops, `:free` additions, deprecations) and record to SQLite `catalog_snapshots` & `profile_history`.
- [x] Generate `docs/model-updates.md` report + `--apply` flag to safely update `router/free` fallbacks without unvetted `coding`/`plan` swaps.
- [x] Add 4-case `src/smoke_test.py` (`orp-gateway smoke-test`: `tool_call`, `diff_edit`, `json_mode`, `reasoning`) recording pass/fail to SQLite `smoke_runs`.

### Phase 4: IDE + MCP Integration (Config & Service Done; 1-Week Live Test Remaining)
- [x] Add VS Code config kit in `ide/` (`roo-code-setup.md`, `continue-config.yaml`, lean `mcp-servers.json` with Context7 + Git, `.rooignore`, `AGENTS.template.md`).
- [x] Implement `orp-gateway service install|uninstall` (Windows Task Scheduler XML, macOS `launchd` plist, Linux `systemd` user unit) and `docs/troubleshooting.md`.
- [x] Pass the clean-machine acceptance test (`git clone` → `uv sync` → `uv run orp-gateway init` → healthy `/health` & passing `doctor` in <5 min) on Windows, macOS, and Linux (`tests/test_clean_acceptance.py`, `uv build` verified).
- [ ] Run a 1-week real-world coding test and review `orp-gateway spend` telemetry against your \$15/month cap (and the \$20/month Cursor subscription benchmark).

### Phase 5: GitHub Remote Workflow (On-the-Move Lane — Repo Templates & Updater Done)
- [x] Add `.github/ISSUE_TEMPLATE/agent-task.yml` (scope, acceptance criteria, allowed files) and `.github/pull_request_template.md`.
- [x] Add `.github/CODEOWNERS` for sensitive files (`src/gateway.py`, `src/config.py`, `src/db.py`, `src/cli.py`, `.github/`, `config/profiles.yaml`) and `.github/dependabot.yml`.
- [x] Add `orp-gateway update` (`src/update.py`) to pull only verified **tagged releases** (`v*`), run `pytest`, and roll back on failure.
- [x] On GitHub: create `agent-ok` / `needs-human` labels and enable branch protection on `main` (`DONE`). Remaining on GitHub UI: link Jules.

### Phase 6: Embedded Local Web UI (M6 Done)
- [x] Serve self-contained local Web UI (`src/ui/index.html`) at `http://127.0.0.1:4000/` alongside `/v1/*` IDE endpoints.
- [x] Add authenticated `/api/spend`, `/api/events`, and `/api/profiles` endpoints (metadata-only).
- [x] Add hermetic tests (`tests/test_ui_api.py`).

### Phase 7: Outcome-Feedback Bandit & Agent Harness Integration (M7 Done)
- [x] Implement pure-Python UCB1 outcome scorer (`src/bandit.py`) over SQLite `requests` and `loop_events`.
- [x] Expose `orp-gateway rank` CLI and authenticated `GET /api/bandit` endpoint.
- [x] Document `NousResearch/hermes-agent` integration in `ide/hermes-agent-setup.md`.

### Phase 8: Daily Analytics & Parallel Worktree Orchestrator (M8 Done)
- [x] **M8a:** Add 14-day daily FinOps rollups (`db.get_daily_analytics`), `alerts.build_daily_digest`, `orp-gateway digest [--send]`, `GET /api/analytics/daily`, `POST /api/actions/daily-digest`, and 14-day SVG bar chart in the Web UI.
- [x] **M8b:** Add ParaDev-style isolated git worktree orchestrator (`src/worktrees.py`), `orp-gateway worktree create|list|diff|merge|remove`, `/api/worktrees*` endpoints with test-gated merge (`pytest`), and Web UI **Parallel Tasks** tab.

### Phase 9: Spend Ledger, Multi-Chat, Master Brain & Parallel UX (M9 Done)
- [x] **M9a (`v0.4.0-a`):** Capture OpenRouter `generation_id` + exact `cost`/`total_cost`, add Request Spend Ledger (`GET /api/ledger`, CSV/JSON export, `DELETE` / 60d retention prune preserving `budget_state`), `$ USD` / `₹ INR` currency switcher across all FinOps tables, and bounded Multi-Chat (`chat_sessions`/`chat_messages`, Markdown/JSON export, delete).
- [x] **M9b (`v0.4.0-b` & `v0.5.0`):** Add `src/master_brain.py`, `orp-gateway brain`, `/api/master-brain*`, and **Model Brain** tab (categorized `code`, `chat`, `image`, `audio`, `video`, `free`, coding levels, USD/INR per-1M pricing, Top-5 weighted picks, urgent live refresh).
- [x] **M9c (UI & Parallel UX):** Replace all remaining native HTML controls with `shadcn/ui` (`Select`, `Dialog`), add `useParallelTasks.ts` for concurrent multi-stream chats, `X-Orp-Task-Id` task binding, `Parallel Tasks` tab, and Top Bar **Running Jobs + In-App Notification Center**.
- [x] **M9d (Context, Auto-Connect & Brand Polish):** Add loopback `.env` auto-connect (`GET /api/local-session`), read-only `@File` / `@Git Diff` / `@GitHub` Web Chat context attachments (`src/context_tools.py`), Active Model USD/INR info strip, Master Brain `output_modalities` & `:batch` filtering, custom **ORP Gateway** logo/favicon, and `h-dvh` responsive layout polish (**60 passed** in `pytest`).

### Phase 10: Product Design System, Connect & Guard, Hardening & Multimodal Chat (M10 Done)
- [x] **M10a (5-Tab Consolidation & Backend Hardening):** Folded `Parallel Tasks` into Chat Playground (`Worktrees` dialog), added `RotatingFileHandler` (`gateway.log`), sliding-window `RATE_LIMIT_RPM=60`, `2 MB` payload guard, `Cache-Control: no-store` API headers, `.pre-commit-config.yaml` `pytest` + `web-lint-build` hooks, and Vite `manualChunks` (`<= 210 kB`).
- [x] **M10b (Unified UI & Connect & Guard):** Added `<PageHeader />`, polished `<Table />`, and `ConnectGuide.tsx` (custom SVG architecture + per-tab mini flows for Roo Code, Continue, Hermes, cURL/Python SDK).
- [x] **M10c (Tooltips & Model-Aware Uploads):** Added Radix `<Tooltip>`/`<InfoTip>`, exposed `input_modalities`/`output_modalities` in `src/master_brain.py`, added capability pills (`Vision`/`Text-only`, `Tools`, `Reasoning`), default-shown clickable `Upload File` + Vision-gated `Upload Image` (drag/drop + paste), and assistant `Retry` (**64 passed** in `pytest`).

### Phase 11: Global UI State, Theme Polish, Chat Ergonomics & `.code-workspace` (M11 Done)
- [x] **M11a (Theme & Spacing Polish):** Upgraded Light/Dark Emerald + Slate/Zinc palette in `index.css`, adaptive `OrpLogo.tsx` & `favicon.svg`, `badge.tsx` contrast, and `CardTitle`/`CardDescription` spacing (`card.tsx`).
- [x] **M11b (Global State & Resilience):** Added `GatewayContext` (`useGateway()`), `localStorage` `USD`/`INR` currency sync, URL hash tab routing (`#chat`..`#ide`), per-view `ErrorBoundary`, debounced/abortable ledger fetches, and **0-warning** `oxlint`.
- [x] **M11c (Chat Ergonomics & `.code-workspace`):** Added smart `.md` long-paste folding + preview modal, per-code-block copy, compact `10px` toolbar micro-labels, `/` quick prompts, est. token counter + `↑` recall + `Esc` stop, and bidirectional VS Code / Antigravity `.code-workspace` Import/Export (`/api/workspace*`, `tests/test_workspace.py`, **65 passed** in `pytest`).
- [x] **M11d (Live Budget Caps, Typography & UI/UX Unification):** Added live `GET/PUT /api/budget`, FinOps **Budget** dialog with presets + OpenRouter limit check, `orp-gateway budget` CLI, raised-button vs. recessed-input design system, offline `Inter Variable` + `JetBrains Mono Variable` fonts, unified compact icon/tooltip actions, and hermetic CI fix (**67 passed** in `pytest`).

### Phase 12: Claude Code Adapter, Secret Firewall & Core Perf Pack (M12 Done)
- [x] **M12a (IDE Workspace Polish & Slug UX):** Added inline `@` file/diff/GitHub autocomplete, auto-detected `Rules: AGENTS.md` toggle (`kind=rules`), `Workspace` badge count, and Model Slug `<InfoTip>`s + `openrouter.ai/models ↗` anchors + Full Catalog Copy/Use actions.
- [x] **M12b (Claude Code + Secret Firewall):** Added Anthropic `/v1/messages` adapter (`src/anthropic_adapter.py`, streaming + `tool_use` + `x-api-key` + **Claude Code** tab in `ConnectGuide.tsx`) and Outbound Secret-Redaction Firewall (`src/secret_guard.py`, `REDACT_OUTBOUND_SECRETS=True`, **70 passed** in `pytest`).
- [x] **M12c (Performance & Hardening Pack):** Added `GZipMiddleware(minimum_size=1024)`, `Cache-Control: public, max-age=31536000, immutable` on `/assets/`, SQLite `requests(timestamp|session_id|task_id)` indexes, `React.lazy` tab splitting (`index` down to `142.87 kB`), `React.memo` chat bubbles, and visibility-aware 30s `/health` heartbeat.

### Phase 13: Settings, Model Intelligence & Harness Optimization (M13 Done)
- [x] **M13a (Settings Dialog & API):** Added `GET/PUT /api/settings` and 4-tab `SettingsDialog.tsx` (`⌘,`) for currency, FX rate, budget/retention limits, guardrails, and write-only masked keys (`tests/test_settings_api.py`, **73 passed**).
- [x] **M13b (Model Details & Comparison):** Enriched `src/master_brain.py` with `description`, `created`, `max_completion_tokens`, `tokenizer`, `cache_read` pricing, and `local_telemetry`; added `ModelDetailDialog.tsx` (`Eye`) and `ModelCompareDialog.tsx` (2–4 models, **74 passed**) + `vitest` suite (`5 passed`).
- [x] **M13c (Harness Optimization & Resilience):** Added `src/harness_opt.py` (`stabilize_cache_prefix`, `compact_stale_tool_messages`, `ModelCooldownTracker`), multi-turn utility cascade in `src/router.py`, Pre-Flight Cost & Value Hint in `ChatView.tsx`, optional `$0` Ollama / LM Studio fallback (`OLLAMA_BASE_URL`) for `router/fast` & `router/autocomplete`, and **`$0` Free-Model Prompt Optimizer** (`POST /api/chat/optimize-prompt` + `PromptOptimizeDialog.tsx` review/clarify/confirm flow, **81 passed** in `pytest`, **6 passed** in `vitest`).
- [x] **M13d (Built-in Stdio MCP Server):** Added zero-dependency `src/mcp_server.py` + `orp-gateway mcp` CLI exposing `orp_get_budget`, `orp_top_models`, `orp_list_worktrees`, and `orp_create_worktree` for Antigravity, Cursor, and Claude Code (`tests/test_mcp_server.py`, **84 passed** in `pytest`).
- [x] **M13e (Slug Search UX & Multi-Repo Workspaces):** Added searchable Override Slug autocomplete with Found/Profile/Not-Found states in `ChatView.tsx`, `.git/HEAD` branch detection, `POST /api/workspace/folders` multi-repo folder support, and grouped Repo/Worktree selector (**85 passed** in `pytest`, **6 passed** in `vitest`).
- [x] **M13f (3-Sub-Page FinOps Spend Split):** Split `FinOpsView.tsx` into `FinOpsOverview.tsx`, `FinOpsLedger.tsx`, and `FinOpsInsights.tsx` with expandable **FinOps Spend** sidebar sub-menu (`Overview`, `Spend Ledger`, `Breakdowns`), synced `Tabs`, `#spend/*` hash routing, and `⌘K` entries.
- [x] **M13g (First-Class Workspace Registry):** Replaced forced `BASE_DIR` default with `data/workspaces.json` (`No Workspace` default for General Chat), added `POST /api/workspaces`, `POST /api/workspaces/{id}/activate`, `DELETE /api/workspaces/{id}`, and **Create / Switch / Detach Workspace** UI in `ChatView.tsx`.
- [x] **M13h (Custom AI Providers):** Added `src/custom_providers.py` (`data/providers.json` + write-only `ORP_PROVIDER_*_KEY` in `.env`), `GET/POST/DELETE /api/providers`, `custom:<provider>/<model>` routing through Budget Cap/Loop Guard/Secret Firewall/Ledger, and **Settings** + **Chat Model Selector** UI (`tests/test_custom_providers.py`).
- [x] **M13i (Custom MCP Servers Registry):** Added `src/mcp_registry.py` (`data/mcp_servers.json`, standard `mcpServers` JSON import, masked env/headers, `initialize` + `tools/list` inspection, and FinOps schema-token overhead warning at `>2,000` tokens/turn), `/api/mcp-servers*` routes, and **Settings → MCP Servers** tab (`tests/test_mcp_registry.py`, **87 passed** in `pytest`).

### Phase 14: Live Profiles & Navigation Polish (Completed)
- [x] **M14a (Live Editable & Promotable Profiles):** Added `save_profile_update`, `PUT /api/profiles/{role:path}`, `POST /api/profiles/auto-pick`, live Profile Editor + **Auto-Pick Best** + plain-English copy in `ProfilesView.tsx`, and 1-click **Set for Profile** in `ModelDetailDialog.tsx` (`tests/test_profiles_api.py`, **89 passed** in `pytest`).
- [x] **M14b (Clean Naming, 2-Sub-Page Connect & Logs, Collapsible Sub-Menus):** Standardized sidebar & `PageHeader` titles, added collapsible `ChevronRight`/`ChevronDown` sidebar sub-menu indicators (`aria-expanded`), and split `Models` (`Top Picks` / `All Models`) and `Smart Routes` (`Route Rules` / `Model Testing`).

### Phase 15: `v0.5.0`–`v0.5.1` Releases, Settings Sidebar & Hermes Chat Runner (Completed)
- [x] **M15a (`v0.5.0`–`v0.5.1` Releases & Settings Sidebar):** Published `v0.5.0` and `v0.5.1` GitHub Releases, and converted `SettingsDialog.tsx` to a two-pane vertical sidebar layout.
- [x] **M15b (Hermes Agent Chat Runner):** Added `src/hermes_bridge.py`, `src/routes_hermes.py` (`GET /api/hermes/status`, `POST /api/hermes/run` SSE), and **Runner** (`Direct` / `Hermes`) toggle in `ChatView.tsx` (`tests/test_hermes_bridge.py`, **92 passed** in `pytest`).

### Phase 16: Bespoke UI/UX Craft, Top Picks Cards & Model Compare (Completed)
- [x] **M16a (Sidebar, Chat & Modal Polish):** Promoted **IDE Setup** & **Doctor & Logs** to top-level items with single-open accordion sub-menus, moved **New Chat** + **Recent Chats** into the left sidebar, split **Workspaces** vs **Isolated Worktrees** dialogs, redesigned `ChatView` with a single-row command bar + centered borderless canvas + unified `rounded-2xl` composer + workspace-aware starters, added `EmptyState`, and converted `ModelDetailDialog` to a two-pane sidebar modal.
- [x] **M16b (Top Picks Cards & `Models → Compare` Sub-Page):** Rendered `Models → Top Picks` (`#brain/top`) as structured cards (`#1` spotlight card + 2-column grid) and added `Models → Compare` (`#brain/compare`) with 4 model slots, quick presets, and shared `ModelCompareMatrix`.
- [x] **M16c (Individual Model Page `#brain/model/<slug>`):** Added `ModelDetailPage.tsx` (`#brain/model/<slug>`) with deep-linkable `hashchange` routing, Turn Cost Estimator (`USD`/`INR`), 4-factor weighted score breakdown, local telemetry + Smoke Test runner, and complete specs; wired `CatalogBrainView` Top Picks cards, All Models rows, and `Eye` buttons to `openModelDetail(m.id)`.
- [x] **M16d (Category Benchmark Cards & Interactive Top-Models Graph):** Added 6 clickable Category Benchmark Cards on `#brain/top` and `TopModelsChart.tsx` below the Top-5 cards with animated metric toggles (`Overall Score`, `4-Factor Breakdown`, `Context Window`, `Cost / 1M`) and per-model focus pills (`TopModelsChart.test.tsx`, `9` Vitest + `92` pytest passed).
- [x] **M16e (3-Tier Surface System, Theme Presets & De-Boxed Shell):** Separated `--sidebar`, `--background`, `--card`, and `--elevated` tokens in `index.css`, added topbar Theme Preset switcher (`Obsidian Emerald`, `Midnight Slate`, `Amber Studio`), de-boxed `PageHeader`, and added top-edge `Card` sheen + translucent topbar.
- [x] **M16f (Top Picks Left-Half Split Inspector & Dotted-Matrix Battery Graph):** Replaced the bottom graph on `#brain/top` with an animated left-half `TopModelInspector.tsx` split panel triggered on model card click, featuring a **Dotted-Matrix Battery Charge Chart**, **4-Factor Morphing Radar**, and quick actions (`TopModelInspector.test.tsx`, `8` Vitest + `92` pytest passed).

### Phase 17: OpenCode / Codex `/v1/responses` & Cleanup (Completed)
- [x] **M17a (`/v1/responses` Adapter & OpenCode Setup):** Added `src/responses_adapter.py` + `POST /v1/responses` in `src/gateway.py` (streaming + tool calls), added **OpenCode · Codex** tab to `ConnectGuide.tsx` and `ide/opencode-setup.md`, and retired obsolete `ModelDetailDialog.tsx` (`94` pytest + `8` Vitest passed).
- [x] **M17b (Workspace-Scoped Spend Attribution):** Tagged Web Chat streams with `X-Orp-Repo` (active Workspace name), added `by_workspace` aggregation to `db.get_finops_insights`, and rendered the **Workspace / Repo** spend table in `FinOpsInsights.tsx` (`test_finops_insights_by_workspace`, `95` pytest + `8` Vitest passed).
- [x] **M17c (ModelDetailPage Breadcrumbs & Editorial Header Polish):** Replaced Back buttons with accessible `Models > All Models > <provider> > <model>` breadcrumbs (`aria-label="Breadcrumb"`), de-boxed the hero header, and standardized section labels (`Composite Score`, `Turn Cost Calculator`, `Gateway Telemetry & Verification`, `Specifications & Parameters`).
- [x] **M17d (Sanitized Diagnostics Bundle & FinOps Markdown Report):** Added `orp-gateway doctor --bundle` (`secret_guard`-redacted JSON diagnostics) and 1-click **Export Report (.md)** in `FinOpsInsights.tsx` (`test_doctor_bundle_redacts_secrets`, `96` pytest + `8` Vitest passed).
- [x] **M17e (Frontend Test Expansion & `v0.5.3` Release):** Added `FinOpsInsights.test.tsx` & `SettingsDialog.test.tsx` (`7` Vitest files / `10` passed, `96` pytest passed), bumped `pyproject.toml` to `0.5.3`, promoted `CHANGELOG.md` `[0.5.3]`, and tagged `v0.5.3`.
- [x] **M17f (Top Picks Top-Split + Bottom-Grid Layout):** Moved `TopModelInspector` to the **right** (`lg:col-span-7`, `slide-in-from-right-4`) beside the selected card + `#1`–`#5` rank switcher (`lg:col-span-5`), placed all unselected models in a responsive bottom `Other Top Picks` grid (`sm:grid-cols-2 xl:grid-cols-4`), and cleaned Markdown syntax from preview descriptions.

### Phase 18: What-If Cost Simulator & Release Wheel Automation (Completed)
- [x] **M18 (Request Log What-If Simulator & Release Wheel CI):** Added per-row **What-If Cost Simulator** (`FinOpsLedger.tsx`, `FinOpsLedger.test.tsx`) and `.github/workflows/release.yml` for automated `uv build` wheel/sdist GitHub Releases (`11` Vitest + `96` pytest passed).

### Phase 19: Full-Stack Bundle E2E & `v0.5.4` Release (Completed)
- [x] **M19 (Full-Stack Bundle E2E & `v0.5.4` Wheel Release):** Added `tests/test_e2e_bundle.py` (`97` pytest + `11` Vitest passed), bumped `pyproject.toml` + `uv.lock` to `0.5.4`, promoted `CHANGELOG.md` `[0.5.4]`, and tagged `v0.5.4` to trigger `.github/workflows/release.yml`.
- [x] **M19b (Zero-Clone `uv tool install` & Clean-Machine Acceptance):** Added `.env` template fallback to `cmd_init` (`src/cli.py`), verified `uv build` (`.whl` + `.tar.gz`), documented `uv tool install` in `README.md`, and added `tests/test_clean_acceptance.py` (`98` pytest + `11` Vitest passed).

### Phase 20: Always-On Top Picks Cockpit, Right-Half Compare & Live Endpoints (Completed)
- [x] **M20 (Live Provider Endpoints + Right-Half Compare + Default Cockpit):** Auto-selected `#1` on `#brain/top` (with mobile rank pills), added **`Inspect` | `Compare Top 5`** tabs in `TopModelInspector.tsx`, and added `GET /api/master-brain/endpoints` (`fetch_model_endpoints`, `test_fetch_model_endpoints_parses_providers`, `99` pytest + `11` Vitest passed).
- [x] **M20b (`ModelDetailPage` Live Providers & `v0.5.5` Release):** Added **Live OpenRouter Hosting Providers** table (`Provider`, `Quantization`, `Context`, `In/Out 1M`) to `ModelDetailPage.tsx`, synced `CHANGELOG.md` `[0.5.5]`, bumped `pyproject.toml` + `uv.lock` to `0.5.5`, and tagged `v0.5.5`.
- [x] **M20c (5-Model Trading Chart, Hover Highlighting & Equal-Height Split):** Added default multi-series **Trading Chart** across all 5 Top models in `TopModelInspector.tsx`, linked left-leaderboard hover (`hoveredModelId`) to live curve & delta highlighting, and matched left/right column heights (`items-stretch`, `flex-1`, `h-full`, `12` Vitest + `99` pytest passed).
- [x] **M20d (`ModelDetailPage` SVG Graph Aesthetics):** Replaced plain bars on `ModelDetailPage.tsx` with the **Dotted-Matrix Battery & 4-Factor Radar** SVG card (`lg:col-span-7`) matched to `Gateway Telemetry & Verification` (`lg:col-span-5`, `items-stretch`), and cleaned Markdown syntax from descriptions.
- [x] **M20e (OpenRouter-Style 4-Tab `ModelDetailPage` & 30m Endpoint Telemetry):** Added 4 sub-tabs (`Overview`, `Providers`, `Telemetry`, `API & Code`) with `:nitro`/`:floor` routing buttons, 30m `uptime_last_30m`/`latency_last_30m`/`throughput_last_30m` columns in `src/master_brain.py`, copyable `cURL` & `Python OpenAI SDK` snippets, and `/api/master-brain/endpoints` regression coverage in `tests/test_e2e_bundle.py` (`12` Vitest + `99` pytest passed).
- [x] **M21 (Sticky-Sidebar Model Cockpit, ScrollSpy & Semantic Theme Sweep):** Converted `ModelDetailPage.tsx` into a sticky-sidebar editorial cockpit with `IntersectionObserver` ScrollSpy + Claude Code CLI snippet, and replaced hardcoded `emerald-*`/`#10b981` accents across `App.tsx`, `ChatView.tsx`, `TopModelInspector.tsx`, `FinOpsOverview.tsx`, and `ConnectGuide.tsx` with `var(--primary)`.
- [x] **M22 (`:free` Hardening, Playwright E2E & `orp-gateway setup`):** Added `429` auto-rotation across Master Brain `:free` fallbacks, data-policy `404` `orp_hint`, Playwright E2E regression suite (`web/e2e/regressions.spec.ts`, `5` passed), and 1-command `orp-gateway setup` (`102` pytest passed).
- [x] **M23 (`orp-cloud` Sibling Repo Shipped):** Bootstrapped & pushed `https://github.com/CVSCharan/orp-cloud` (Bun + Hono + Drizzle ORM + Postgres RLS, `GitSandboxExecutor`, GitHub OAuth, Turnstile, SSE job stream, Role-Aware `web/` Console, and `gh`-style `orp-cloud` CLI; CI green).

---

## Decision Log

| Date | Decision | Rationale |
| :--- | :--- | :--- |
| 2026-12-11 | Created `docs/` context & progress tracking structure before implementation. | Keeps architecture, phase boundaries, and model-update rules clear across sessions. |
| 2026-12-11 | Revised architecture to a **Personal Cursor-Style Stack** (VS Code + Roo Code/Cline + Continue + lean MCPs + Local OpenRouter Gateway). | Industry best practice: avoids rebuilding an IDE while giving Cursor-grade agentic coding, MCP tools, and strict cost control. |
| 2026-12-11 | Keep active MCP count lean (3–5 max) and enable prompt caching. | Prevents tool-schema bloat from inflating input token costs on every agent turn. |
| 2026-12-11 | Adopt **Accuracy-First, Loop-Free** routing: use vetted high-weight models for `plan`/`coding` and restrict `fast`/`free` to non-edit utilities. | Prevents broken diffs, repeated revisions, and retry loops that waste more tokens and time than a strong first-pass model. |
| 2026-12-11 | Added SSE `tool_calls` pass-through, `supported_parameters` filtering, smoke-test gate, `127.0.0.1` binding, and Windows `start-gateway.ps1` to close production gaps. | Ensures IDE agents don't break on streaming/tool calls and prevents unvetted models from causing loops. |
| 2026-12-11 | Resolved doc inconsistencies: standardized profile names (`autocomplete`, `fast`, `plan`, `coding`, `reasoning`, `free`, `auto`), defined `router/auto` heuristic, hash-based loop detection, budget-aware fallbacks, and smoke-testing of fallback models. | Eliminates ambiguity before Phase 1 implementation. |
| 2026-12-11 | Locked Phase 0 defaults: Custom Python Gateway, Roo Code + Continue, cloud-only start (Ollama-ready), \$15/mo hard cap (\$10 soft alert / \$5 buffer). | Enables immediate Phase 1 scaffolding with clean, minimal setup overhead. |
| 2026-12-11 | Implemented pure-Python UCB1 outcome scorer (`src/bandit.py`) and documented `NousResearch/hermes-agent` integration (`M7`). | Enables data-driven ranking over vetted models without heavy GPU/RL dependencies. |
| 2026-12-11 | Adopted two-lane remote workflow (Lane A: local gateway at desk; Lane B: Phone → GitHub Issue → Cloud Agent → PR → tagged release) and added Phase 5. | Enables safe mobile tasking via GitHub without exposing `127.0.0.1:4000` or sharing OpenRouter secrets with cloud agents. |
| 2026-12-11 | Released `v0.2.0` (Web UI controls, M1c containers, streaming 5xx fallback, pooling) and added `GET /api/free-models` (text-only `:free` chat with `HTTP 400` block on agentic `tools`). | Allows safe `$0` testing/chat while keeping agentic coding strictly on vetted models. |
| 2026-12-11 | Released `v0.1.0` on `main`, created `agent-ok`/`needs-human` labels, added streaming 5xx fallback + connection pooling + `X-Request-Id`, and kept UI embedded (no Next.js/React). | Keeps single-process simplicity while matching production reliability and UI/CLI security boundaries. |
| 2026-12-11 | Standardized on cross-platform `uv` + `orp-gateway` CLI (`init`, `serve`, `doctor`, `spend`, `sync-models`, `smoke-test`, `service`), dropping `start-gateway.ps1` and moving 3-OS CI matrix into Phase 1. | Enables "clone, 3 commands, running in <5 min" on Windows, macOS, and Linux with one reproducible toolchain. |
| 2026-12-11 | Completed M1a & M1b (PR #1 green across Ubuntu, macOS, Windows + gitleaks); deferred M1c containers until after M2. | Core gateway, CLI, packaging, and 3-OS portability verified before starting M2 SQLite telemetry. |
| 2026-12-11 | Completed **M8** (PR #11 green across 3 OSes + gitleaks): 14-day Daily Analytics, Telegram Digest, and ParaDev-style `.worktrees/` orchestrator with test-gated merge. | Enables daily FinOps visibility and safe parallel agent/task isolation without leaving the single-process Python stack. |
| 2026-12-11 | Released **`v0.3.0`** (PRs #12–#15): added [docs/user-guide.md](./user-guide.md), enabled `main` branch protection, and rebuilt the Web UI with `Vite + React + Tailwind v4 + shadcn/ui` (`web/` → `src/ui/dist/`) + `web-build` CI job. | Delivers a production-grade UI cockpit while preserving the single-process Python runtime (`uv run orp-gateway serve`). |
| 2026-12-11 | Renamed project, package, CLI, headers (`X-Orp-*`), service units, and local/remote repo slug from `ops-router` (`OPS Router`) to **`orp-gateway`** (`ORP Gateway`); rebuilt `web/` → `src/ui/dist/` and verified `53 passed` on macOS (`uv run pytest`). | Aligns repository and CLI naming with the **Open Router Platform** workspace and removes `ops` ambiguity. |
| 2026-12-11 | Added open-source governance files ([`LICENSE`](../LICENSE), [`CONTRIBUTING.md`](../CONTRIBUTING.md), [`SECURITY.md`](../SECURITY.md)) and updated [`web/README.md`](../web/README.md) & [`docs/user-guide.md`](./user-guide.md) to match the custom `shadcn/ui` cockpit. | Prepares the repository for public collaboration with clear contributor CI gates and private security reporting. |
| 2026-12-11 | Shipped `v0.4.0-a` + `v0.4.0-b` + `v0.5.0`: FinOps Request Ledger (`generation_id`, CSV/JSON export, retention delete/prune, USD/INR toggle), bounded Multi-Chat, and **Master Brain** categorized catalog & Top-5 ranker (`src/master_brain.py`, `orp-gateway brain`, `CatalogBrainView.tsx`); **57 passed** (`pytest`). | Delivers 1:1 OpenRouter cost cross-verification, zero-bloat multi-chat, and scheduled/urgent category-level model intelligence. |
| 2026-12-11 | Upgraded Web UI to parallel multi-stream chats (`useParallelTasks.ts`), `Parallel Tasks` (`X-Orp-Task-Id` binding), `shadcn/ui` `Select`/`Dialog`, and In-App Notification Center (`78581d1`). | Enables concurrent chats & `pytest`-gated merges without losing stream state across tabs, with clear completion alerts. |
| 2026-12-11 | Decided to keep **`orp-gateway`** strictly local-first (SQLite, IDE/Hermes harness, Lane B via GitHub Issues/Jules) and defer any cloud/RBAC/IP-quota edition to a separate future sibling repo (`orp-cloud`). | Preserves `< 5 min` zero-cloud open-source adoption while leaving a clean path for a hosted multi-user demo later. |
| 2026-12-11 | Added loopback `.env` auto-connect (`/api/local-session`), `@File`/`@Git Diff`/`@GitHub` context attachments (`src/context_tools.py`), Master Brain modality/prior fixes, custom **ORP Gateway** SVG logo/favicon, and `h-dvh` layout polish (`60 passed`). | Removes manual key copy-paste on localhost, brings safe repo/GitHub context into Web Chat, and delivers a cohesive developer-first UI. |
| 2026-12-12 | Shipped `GatewayContext`, per-view `ErrorBoundary`, adaptive Light/Dark Emerald palette, Chat `.md` long-paste folding, and bidirectional `.code-workspace` Import/Export (`65 passed`). | Eliminates prop drilling & stale fetches (0-warning `oxlint`), ensures Light/Dark visual parity, and enables seamless multi-root workspace handoff with VS Code & Antigravity without leaking secrets. |
| 2026-12-12 | Added live `PUT /api/budget` + `orp-gateway budget` CLI, bundled offline `Inter` + `JetBrains Mono` variable fonts, and unified compact icon/tooltip controls (`67 passed`). | Lets OSS users adjust caps without restarts, removes hardcoded `$15` UI strings, and standardizes typography and button/input hierarchy across every view. |
| 2026-12-12 | Added Anthropic `/v1/messages` adapter, Outbound Secret-Redaction Firewall, and Core Performance Pack (`GZipMiddleware`, SQLite indexes, `React.lazy`, `React.memo`; `70 passed`). | Unlocks native **Claude Code** support alongside VS Code/Hermes, blocks accidental credential leaks before leaving localhost, and optimizes both API latency and initial bundle boot. |
| 2026-12-15 | Added **Phase 13** hardening backlog (atomic budget reservations, streamed body-size & multi-endpoint rate limits, single-source version `pyproject.toml` ↔ `gateway.py`, and explicit `noindex` local UI metadata; tracked alongside `orp-cloud/docs/remediation-audit.md`). | Aligns `orp-gateway` with ecosystem engineering standards: strict hard-cap enforcement under concurrency, consistent rate/body protection across all adapters, and zero version drift. |
