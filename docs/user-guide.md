# ORP Gateway — Complete User Guide

> **Who this is for:** Developers who want multi-model AI coding workflows in **VS Code** (or a local browser cockpit) using **OpenRouter** with configurable **budget thresholds**, **loop detection**, and **parallel task worktrees**—with a local control plane and SQLite ledger.

---

## 1. How It Works (Visual Overview)

`orp-gateway` runs locally on your machine (`http://127.0.0.1:4000`) and acts as a smart traffic controller between your editor/UI and OpenRouter:

```mermaid
flowchart LR
    VSC["VS Code (Roo Code + Continue)"] -->|"http://127.0.0.1:4000/v1"| GW["ORP Gateway"]
    UI["Local Web UI (Browser)"] -->|"http://127.0.0.1:4000/"| GW
    HRM["Hermes Agent (Optional)"] -->|"http://127.0.0.1:4000/v1"| GW

    subgraph GW["ORP Gateway (Local Python Process)"]
        AUTH["Bearer Auth (GATEWAY_API_KEY)"]
        BUD["Budget Guard ($10 Soft / $15 Cap)"]
        LOOP["Loop Guard (3-Repeat Hash)"]
        ROUTE["Profile Router + Prompt Cache"]
        DB["SQLite Telemetry (Metadata Only)"]
        AUTH --> BUD --> LOOP --> ROUTE --> DB
    end

    ROUTE -->|"HTTPS + Stream SSE"| OR["OpenRouter API"]
    DB -->|"Optional Outbound Alerts"| TG["Telegram Alerts & Daily Digest"]
```

### Why Use This Instead of Calling OpenRouter Directly?
1. **No runaway bills:** Checks your SQLite spend ledger *before* every upstream call (\$10 soft alert, \$15 hard stop).
2. **No stuck agent loops:** Hashes repeated tool calls/diffs per session and escalates once or halts cleanly after 3 repeats.
3. **Right model per task:** Sends planning/coding to vetted high-weight models, autocomplete/utility to fast/cheap models, and `$0` chat to `:free` models.
4. **Full visibility:** Embedded Web UI with 14-day daily spend charts, live OpenRouter balance reconciliation, and UCB1 model rankings.

---

## 2. Quickstart Setup (< 5 Minutes)

### Prerequisites
- [`git`](https://git-scm.com/)
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (manages Python 3.11+ automatically)
- An [OpenRouter API key](https://openrouter.ai/) with a **\$15/month spending limit** and **auto-top-up turned OFF**

### Step-by-Step Commands

```bash
# 1. Clone and install locked dependencies
git clone https://github.com/CVSCharan/orp-gateway.git
cd orp-gateway
uv sync --locked

# 2. Create .env, generate your local GATEWAY_API_KEY, and initialize SQLite
uv run orp-gateway init

# 3. Verify your environment and OpenRouter connectivity
uv run orp-gateway doctor --network

# 4. Start the gateway + Web UI on http://127.0.0.1:4000
uv run orp-gateway serve
```

> [!TIP]
> To auto-start `orp-gateway` whenever you log in (Windows Task Scheduler, macOS `launchd`, or Linux `systemd`), run:
> `uv run orp-gateway service install`

---

## 3. Using the Embedded Web UI (`http://127.0.0.1:4000/`)

Open `http://127.0.0.1:4000/` in your browser—if `GATEWAY_API_KEY` is configured in `.env`, the UI auto-connects immediately (otherwise paste it in the top bar and click **Connect**). Supports Dark/Light mode, 3 Theme Presets (**Obsidian Emerald**, **Midnight Slate**, **Amber Studio**), `Ctrl+K` / `⌘K` command palette, and `?` Help Guide.

| Tab | What You Can Do |
| :--- | :--- |
| **New Chat / Recent Chats** | Switch between **Direct** and **Hermes** (`Runner` toggle when `hermes` is installed), pick categorized models/profiles or custom providers (`custom:<id>/<model>`), expand **Override Slug**, run **`$0` Prompt Optimizer**, upload files/images, use `/` quick prompts or `@` autocomplete, toggle `Rules`, attach **`@File`**, **`@Diff`**, or **`@GH`**, manage **Workspaces** & **Isolated Worktrees** in separate dialogs, and switch threads from **Recent Chats** in the left sidebar. |
| **Usage & Budget** *(Overview · Request Log · Analytics)* | Adjust monthly soft/hard caps live (**Budget** dialog or `orp-gateway budget`), track spend in **`$ USD` or `₹ INR`**, inspect the **14-day Daily Spend SVG chart**, burn-rate, **Workspace / Repo** spend (`X-Orp-Repo`) & model reliability analytics, export a 1-click **Markdown FinOps Report**, search/export/prune the **Request Log**, or sync OpenRouter balance. |
| **Models** *(Top Picks · All Models · Compare)* | Browse **6 Category Benchmark Cards** (`code`, `chat`, `image`, `audio`, `video`, `free`), click any Top-5 card to open its right-side **Dotted-Matrix Battery & 4-Factor Radar** inspector (`TopModelInspector`) with remaining picks below, open the deep-linkable **`#brain/model/<slug>`** Individual Model Page (breadcrumbs `Models > All Models > <provider> > <model>`, Turn Cost Calculator, Gateway Telemetry & Verification), compare **2–4 models** on **Compare** (`#brain/compare`), and click **Sync Catalog**. |
| **Smart Routes** *(Route Rules · Model Testing)* | Edit `config/profiles.yaml` live (**Route Rules / `#profiles`**: 3-card KPI summary, search, `Cards \| Table` view switcher, Primary Model → Fallbacks chain, Max Tokens, Prompt Caching) or **Auto-Pick Best**, and open **Model Testing** to run 4-case verification tests, view **Live Outcome Win-Rate** rankings, and run **Sync Catalog**. |
| **IDE Setup** | Copy-ready setup guides for **Roo Code**, **Continue**, **Claude Code** (`/v1/messages`), **OpenCode · Codex** (`opencode.json` + `/v1/responses`), **Hermes Agent**, and **cURL / Python SDK**. |
| **Doctor & Logs** | Run **Environment Doctor** (`Python >= 3.11`, `.env`, port `4000`, SQLite dirs; or `orp-gateway doctor --bundle` for sanitized JSON diagnostics) and inspect **Loop Guard Events** and metadata-only **Recent Requests**. |

> [!TIP]
> Press **`⌘,`** / **`Ctrl+,`** (or click the gear icon in the top bar) to open **Settings** — configure General defaults, Budget & Retention, Guardrails, Write-Only API Keys, **Custom AI Providers**, and **MCP Servers** (`mcpServers` JSON import + schema-token overhead meter).

---

## 4. Connecting VS Code (Cursor-Style Workflow)

Follow [ide/roo-code-setup.md](../ide/roo-code-setup.md) to point **Roo Code** and **Continue** at `http://127.0.0.1:4000/v1` using your `GATEWAY_API_KEY`.

### Which Profile Should You Pick?

```mermaid
flowchart TD
    TASK["What are you doing?"]
    TASK -->|"Tab autocomplete in editor"| AUTO["router/autocomplete (Continue FIM)"]
    TASK -->|"Quick Q&A, commit msg, summary"| FAST["router/fast (Low-cost utility)"]
    TASK -->|"Architecture & multi-file plan"| PLAN["router/plan (Roo Architect)"]
    TASK -->|"Writing & editing code with tools"| CODE["router/coding (Roo Code)"]
    TASK -->|"Hard bug or stuck loop"| REAS["router/reasoning (Deep debug)"]
    TASK -->|"Zero-cost chat experiment"| FREE["router/free ($0 chat only)"]
    TASK -->|"Let gateway decide automatically"| HAUTO["router/auto (Heuristic router)"]
```

> [!IMPORTANT]
> **Free Models Rule:** `:free` models are great for chat and quick questions, but `orp-gateway` blocks agentic `tools` requests on `:free` models (`HTTP 400`) so weak free models never corrupt multi-file code edits.

---

## 5. How Budget, Loop & Context Guardrails Protect You

```mermaid
sequenceDiagram
    participant IDE as VS Code / Web UI
    participant GW as ORP Gateway
    participant DB as SQLite (budget_state)
    participant OR as OpenRouter

    IDE->>GW: POST /v1/chat/completions
    GW->>DB: Check current month spend
    alt Spend >= $15.00
        GW-->>IDE: 429 Hard Cap Reached (use router/free)
    else Spend >= $10.00 and role is plan/reasoning
        GW-->>IDE: 429 Soft Buffer Active (coding/fast still allowed)
    else Budget OK
        GW->>GW: Check 3-repeat tool/diff hash (Loop Guard)
        GW->>OR: Forward normalized request + cache_control
        OR-->>GW: Stream SSE chunks + usage
        GW->>DB: Log metadata only (no prompt/response bodies)
        GW-->>IDE: Stream response to editor
    end
```

### Context Engineering Best Practices
- **One task = one fresh session (or worktree):** Start a new Roo Code task or `.worktrees/<task>` workspace for each feature so conversation history stays focused.
- **Keep MCPs lean (3–5 max):** Use [ide/mcp-servers.json](../ide/mcp-servers.json) (Context7 + Git) so tool schemas do not bloat every turn.
- **Watch the 32k alert:** `orp-gateway` logs a high-context warning if `prompt_tokens > 32,000`—that is your cue to start a fresh task or compress history.

---

## 6. Daily & Weekly Command Reference

```bash
# Daily FinOps & digest
uv run orp-gateway spend --live       # Local SQLite + OpenRouter /api/v1/key balance
uv run orp-gateway digest --send      # Print today's summary & send to Telegram

# Parallel task workspaces (ParaDev-style)
uv run orp-gateway worktree create feat-auth
uv run orp-gateway worktree list
uv run orp-gateway worktree diff feat-auth
uv run orp-gateway worktree merge feat-auth   # Runs pytest before merging into main

# Weekly model maintenance
uv run orp-gateway rank               # View UCB1 reliability rankings from your telemetry
uv run orp-gateway sync-models        # Check OpenRouter for new models & price drops
uv run orp-gateway smoke-test --model <provider/model-id>
```

---

## 7. Optional Telegram Alerts

Add these two optional keys to `.env` (leave blank to disable):
```ini
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=987654321
```
`orp-gateway` sends **outbound-only** alerts (no open ports) when you cross the **\$10 soft alert**, hit the **\$15 hard cap**, trigger a **Loop Guard halt**, or run `orp-gateway digest --send`.
