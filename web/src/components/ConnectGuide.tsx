import { useState } from "react";
import { Bot, ChevronRight, Code2, Copy, Cpu, Globe, Layers, Terminal, Wrench } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";

const CLI_DAEMON_SNIPPET = `# 1. Install globally once (no repo clone needed)
uv tool install git+https://github.com/CVSCharan/orp-gateway.git

# 2. Run 1-command setup (creates ~/.config/orp-gateway/.env & starts background daemon)
orp-gateway setup

# You can now close your terminal — gateway stays running at http://127.0.0.1:4000
orp-gateway service status
orp-gateway spend

# Optional: Always-On Cloud Runner CLI (orp-cloud)
orp-cloud login --api-url https://your-orp-cloud.fly.dev --token <YOUR_JWT>
orp-cloud run "Fix failing tests" --mode review --watch`;

const MCP_IDE_SNIPPET = `// Cursor / Antigravity / Windsurf — MCP Server Config (mcp_config.json)
{
  "mcpServers": {
    "orp-gateway": {
      "command": "orp-gateway",
      "args": ["mcp"]
    }
  }
}

// OpenAI-Compatible Base URL (for Cursor / Windsurf custom model settings)
Base URL: http://127.0.0.1:4000/v1
API Key:  <GATEWAY_API_KEY from ~/.config/orp-gateway/.env>
Models:   router/coding, router/plan, router/fast, router/auto`;

const ROO_SNIPPET = `Provider: OpenAI Compatible
Base URL: http://127.0.0.1:4000/v1
API Key:  <GATEWAY_API_KEY from .env>

Mode Mapping:
  Architect -> router/plan
  Code      -> router/coding
  Ask       -> router/fast (or router/free)`;

const CONTINUE_SNIPPET = `# ~/.continue/config.yaml
models:
  - name: ORP Coding
    provider: openai
    model: router/coding
    apiBase: http://127.0.0.1:4000/v1
    apiKey: <GATEWAY_API_KEY>

tabAutocompleteModel:
  name: ORP Autocomplete
  provider: openai
  model: router/autocomplete
  apiBase: http://127.0.0.1:4000/v1
  apiKey: <GATEWAY_API_KEY>`;

const HERMES_SNIPPET = `export OPENAI_BASE_URL="http://127.0.0.1:4000/v1"
export OPENAI_API_KEY="<GATEWAY_API_KEY from .env>"

# Run Hermes against ORP Gateway (shares monthly cap & Loop Guard)
hermes --model router/coding
# Optional: tag requests with X-Orp-Task-Id for worktree spend tracking`;

const CLAUDE_CODE_SNIPPET = `export ANTHROPIC_BASE_URL="http://127.0.0.1:4000"
export ANTHROPIC_AUTH_TOKEN="<GATEWAY_API_KEY from .env>"

# Run Claude Code through ORP Gateway (Budget Cap + Loop Guard + Secret Redaction)
claude --model router/coding

# Optional: Expose budget, Master Brain & worktrees to Claude Code / Antigravity / Cursor via MCP:
# command: uv  args: ["run", "orp-gateway", "mcp"]`;

const OPENCODE_SNIPPET = `// opencode.json (project root or ~/.config/opencode/opencode.json)
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "orp-gateway": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "ORP Gateway (Local FinOps)",
      "options": {
        "baseURL": "http://127.0.0.1:4000/v1",
        "apiKey": "{env:GATEWAY_API_KEY}"
      },
      "models": {
        "router/coding": { "name": "ORP Coding (Vetted + Cached)" },
        "router/plan": { "name": "ORP Plan (Architect)" },
        "router/fast": { "name": "ORP Fast (Utility)" },
        "router/free": { "name": "ORP Free ($0)" }
      }
    }
  }
}

# Or for OpenAI Codex CLI (/v1/responses + /v1/chat/completions):
export OPENAI_BASE_URL="http://127.0.0.1:4000/v1"
export OPENAI_API_KEY="<GATEWAY_API_KEY from .env>"`;

const SDK_SNIPPET = `# cURL quick test
curl http://127.0.0.1:4000/v1/chat/completions \\
  -H "Authorization: Bearer <GATEWAY_API_KEY>" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"router/auto","messages":[{"role":"user","content":"Hello"}]}'

# Python OpenAI SDK
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="<GATEWAY_API_KEY>")
resp = client.chat.completions.create(model="router/coding", messages=[{"role": "user", "content": "Hi"}])`;

function copyText(text: string, label: string) {
  navigator.clipboard.writeText(text);
  toast.success(`Copied ${label}`);
}

function StepRow({ num, title, body }: { num: string; title: string; body: string }) {
  return (
    <div className="flex items-start gap-3">
      <span className="mt-0.5 flex h-5 w-6 shrink-0 items-center justify-center rounded border border-primary/40 bg-primary/10 font-mono text-[10px] font-semibold text-primary">
        {num}
      </span>
      <div className="space-y-0.5 text-xs">
        <div className="font-medium text-foreground">{title}</div>
        <div className="text-muted-foreground">{body}</div>
      </div>
    </div>
  );
}

interface SetupGuideItem {
  id: string;
  label: string;
  subtitle: string;
  icon: typeof Terminal;
  flowSource: string;
  flowRoute: string;
  badgeLabel: string;
  copyLabel: string;
  snippet: string;
  steps: Array<{ num: string; title: string; body: string }>;
}

const SETUP_GUIDES: SetupGuideItem[] = [
  {
    id: "cli",
    label: "CLI & Daemon",
    subtitle: "Zero-clone + background service",
    icon: Terminal,
    flowSource: "orp-gateway setup",
    flowRoute: "OS Daemon :4000",
    badgeLabel: "Zero-Clone CLI & Daemon",
    copyLabel: "CLI & Daemon setup",
    snippet: CLI_DAEMON_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Install Globally Without Cloning",
        body: "Install once via uv tool install — works from any project directory just like gh.",
      },
      {
        num: "02",
        title: "Run orp-gateway setup (Background Daemon)",
        body: "Saves ~/.config/orp-gateway/.env (0600) and starts launchd / systemd / Task Scheduler so you can close your terminal.",
      },
      {
        num: "03",
        title: "Optional: orp-cloud CLI for Remote Runs",
        body: "Dispatch tasks with orp-cloud run when your laptop is off and approve diffs via orp-cloud approve.",
      },
    ],
  },
  {
    id: "roo",
    label: "VS Code · Roo Code",
    subtitle: "OpenAI Compatible + modes",
    icon: Code2,
    flowSource: "Roo Code",
    flowRoute: "router/coding",
    badgeLabel: "Roo Code Settings",
    copyLabel: "Roo Code settings",
    snippet: ROO_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Open Roo Code / Cline API Settings",
        body: "Set API Provider to OpenAI Compatible.",
      },
      {
        num: "02",
        title: "Enter Local Gateway URL & Key",
        body: "Use http://127.0.0.1:4000/v1 and your GATEWAY_API_KEY from .env.",
      },
      {
        num: "03",
        title: "Assign Mode Profiles",
        body: "Map Architect → router/plan, Code → router/coding, Ask → router/fast.",
      },
    ],
  },
  {
    id: "continue",
    label: "VS Code · Continue",
    subtitle: "Tab autocomplete FIM",
    icon: Layers,
    flowSource: "Continue FIM",
    flowRoute: "autocomplete",
    badgeLabel: "~/.continue/config.yaml",
    copyLabel: "Continue config",
    snippet: CONTINUE_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Open Continue Config",
        body: "Edit ~/.continue/config.yaml in VS Code.",
      },
      {
        num: "02",
        title: "Point Tab Autocomplete to router/autocomplete",
        body: "Keeps inline FIM completions fast and separated from multi-file coding.",
      },
      {
        num: "03",
        title: "Save & Reload Window",
        body: "Requests appear automatically in FinOps Spend.",
      },
    ],
  },
  {
    id: "claude",
    label: "Claude Code",
    subtitle: "Native /v1/messages",
    icon: Cpu,
    flowSource: "Claude Code",
    flowRoute: "/v1/messages",
    badgeLabel: "Claude Code CLI",
    copyLabel: "Claude Code env",
    snippet: CLAUDE_CODE_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Set ANTHROPIC_BASE_URL & Auth Token",
        body: "ORP Gateway natively translates Anthropic /v1/messages (streaming & tool_use).",
      },
      {
        num: "02",
        title: "Run Claude Code Against Any Profile",
        body: "Use router/coding, router/plan, or router/auto with full Loop Guard & Budget Cap.",
      },
      {
        num: "03",
        title: "Outbound Secret Firewall Active",
        body: "Accidental sk-/ghp_/AKIA tokens are automatically redacted before leaving localhost.",
      },
    ],
  },
  {
    id: "opencode",
    label: "OpenCode · Codex",
    subtitle: "opencode.json + /v1/responses",
    icon: Globe,
    flowSource: "OpenCode / Codex",
    flowRoute: "/v1/responses",
    badgeLabel: "opencode.json / Codex CLI",
    copyLabel: "OpenCode config",
    snippet: OPENCODE_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Add opencode.json Provider",
        body: "Point OpenCode's @ai-sdk/openai-compatible provider to http://127.0.0.1:4000/v1.",
      },
      {
        num: "02",
        title: "Supports /v1/chat/completions & /v1/responses",
        body: "Codex CLI and modern OpenAI SDKs work natively with streaming, tool calls, and budget caps.",
      },
      {
        num: "03",
        title: "Optional Local MCP Tools",
        body: "Attach `uv run orp-gateway mcp` so OpenCode can check remaining budget or create worktrees.",
      },
    ],
  },
  {
    id: "mcp",
    label: "Cursor · Antigravity · MCP",
    subtitle: "mcp_config.json + Base URL",
    icon: Wrench,
    flowSource: "Cursor / Antigravity",
    flowRoute: "orp-gateway mcp",
    badgeLabel: "mcp_config.json / Base URL",
    copyLabel: "MCP & Cursor config",
    snippet: MCP_IDE_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Register Stdio MCP Server",
        body: "Add orp-gateway mcp to mcp_config.json to expose live budget, Master Brain Top-5, and worktree tools.",
      },
      {
        num: "02",
        title: "Optional: Custom OpenAI Base URL",
        body: "Point Cursor or Windsurf custom models to http://127.0.0.1:4000/v1 with router/coding.",
      },
      {
        num: "03",
        title: "Protected by Local Budget & Secret Guard",
        body: "All tool calls share your $15/mo hard cap and outbound secret redaction.",
      },
    ],
  },
  {
    id: "hermes",
    label: "Hermes Agent",
    subtitle: "Worktrees + task attribution",
    icon: Bot,
    flowSource: "Hermes CLI",
    flowRoute: "worktree + cap",
    badgeLabel: "Hermes CLI",
    copyLabel: "Hermes commands",
    snippet: HERMES_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Export Local Gateway Env",
        body: "Hermes only ever sees GATEWAY_API_KEY—your OpenRouter key stays in .env.",
      },
      {
        num: "02",
        title: "Launch Inside a Worktree (Recommended)",
        body: "Create a branch in Chat → Worktrees, cd .worktrees/<task>, then run Hermes.",
      },
      {
        num: "03",
        title: "Review & Merge via pytest",
        body: "Inspect diff and run Test & Merge from Chat → Worktrees.",
      },
    ],
  },
  {
    id: "sdk",
    label: "cURL / OpenAI SDK",
    subtitle: "Python, JS & direct HTTP",
    icon: Code2,
    flowSource: "SDK / cURL",
    flowRoute: "router/auto",
    badgeLabel: "cURL / SDK",
    copyLabel: "cURL snippet",
    snippet: SDK_SNIPPET,
    steps: [
      {
        num: "01",
        title: "Use Any OpenAI-Compatible Client",
        body: "Works with OpenAI Python/JS SDKs, Aider, OpenCode, or cURL.",
      },
      {
        num: "02",
        title: "Pass Optional Attribution Headers",
        body: "Add X-Orp-Session-Id, X-Orp-Task-Id, or X-Orp-Mode for per-tool FinOps breakdowns.",
      },
      {
        num: "03",
        title: "Verify with Doctor",
        body: "Run Environment Doctor in Doctor & Logs if you see connection or auth errors.",
      },
    ],
  },
];

export function ConnectGuide() {
  const [activeId, setActiveId] = useState<string>("cli");
  const activeGuide = SETUP_GUIDES.find((g) => g.id === activeId) ?? SETUP_GUIDES[0];
  const ActiveIcon = activeGuide.icon;

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0 flex-1 overflow-x-auto">
            <svg
              viewBox="0 0 760 112"
              className="h-auto w-full max-w-2xl"
              role="img"
              aria-label="ORP Gateway routing flow diagram"
            >
              <rect x="4" y="10" width="194" height="92" rx="10" className="fill-muted/30 stroke-border" />
              <text x="20" y="34" className="fill-foreground text-[12px] font-semibold">
                Your Clients
              </text>
              <text x="20" y="54" className="fill-muted-foreground text-[10px] font-mono">
                • VS Code (Roo / Continue)
              </text>
              <text x="20" y="70" className="fill-muted-foreground text-[10px] font-mono">
                • Claude Code / OpenCode
              </text>
              <text x="20" y="86" className="fill-muted-foreground text-[10px] font-mono">
                • CLI Daemon / Cursor MCP
              </text>

              <path
                d="M202 56 H264"
                stroke="var(--primary)"
                strokeWidth="2"
                strokeDasharray="4 3"
                strokeLinecap="round"
              />
              <circle cx="264" cy="56" r="3.5" fill="var(--primary)" />

              <rect
                x="270"
                y="8"
                width="228"
                height="96"
                rx="10"
                className="fill-card"
                stroke="var(--primary)"
                strokeOpacity="0.6"
                strokeWidth="1.5"
              />
              <text x="288" y="34" className="fill-foreground text-[12px] font-semibold">
                ORP Gateway (127.0.0.1:4000)
              </text>
              <text x="288" y="53" className="fill-muted-foreground text-[10px] font-mono">
                1. Bearer Auth (GATEWAY_API_KEY)
              </text>
              <text x="288" y="69" className="fill-muted-foreground text-[10px] font-mono">
                2. Budget Cap + Loop Guard
              </text>
              <text x="288" y="85" className="fill-muted-foreground text-[10px] font-mono">
                3. Prompt Cache + Secret Firewall
              </text>

              <path d="M502 56 H562" stroke="var(--primary)" strokeWidth="2" strokeLinecap="round" />
              <circle cx="562" cy="56" r="3.5" fill="var(--primary)" />

              <rect x="568" y="16" width="186" height="80" rx="10" className="fill-muted/30 stroke-border" />
              <text x="586" y="44" className="fill-foreground text-[12px] font-semibold">
                OpenRouter API
              </text>
              <text x="586" y="63" className="fill-muted-foreground text-[10px] font-mono">
                Vetted Coding &amp; Reasoning
              </text>
              <text x="586" y="79" className="fill-muted-foreground text-[10px] font-mono">
                + $0 Free Tier Rotation
              </text>
            </svg>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2 lg:flex-col lg:items-end">
            <Button
              variant="outline"
              size="sm"
              onClick={() => copyText("http://127.0.0.1:4000/v1", "Base URL")}
              className="font-mono text-xs"
            >
              <Copy className="h-3.5 w-3.5" />
              http://127.0.0.1:4000/v1
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => copyText("grep GATEWAY_API_KEY .env", "key lookup command")}
              className="font-mono text-xs"
            >
              <Terminal className="h-3.5 w-3.5" />
              grep GATEWAY_API_KEY .env
            </Button>
          </div>
        </div>
      </Card>

      <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-12">
        <Card className="flex h-full flex-col justify-between p-2.5 lg:col-span-4">
          <nav aria-label="Client and CLI setup integrations" className="space-y-1">
            {SETUP_GUIDES.map((item) => {
              const Icon = item.icon;
              const isActive = item.id === activeGuide.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-current={isActive ? "page" : undefined}
                  onClick={() => setActiveId(item.id)}
                  className={`flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left transition-colors ${
                    isActive
                      ? "border border-primary/25 bg-primary/10 text-primary"
                      : "border border-transparent text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                  }`}
                >
                  <span className="flex min-w-0 items-center gap-2.5">
                    <Icon className="h-4 w-4 shrink-0" />
                    <span className="min-w-0">
                      <span className="block truncate text-xs font-medium">{item.label}</span>
                      <span className="block truncate text-[10px] opacity-75">{item.subtitle}</span>
                    </span>
                  </span>
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" />
                </button>
              );
            })}
          </nav>

          <div className="mt-3 border-t border-border/60 px-2.5 pt-2.5 font-mono text-[10px] text-muted-foreground">
            All clients share your local cap, Loop Guard &amp; FinOps ledger.
          </div>
        </Card>

        <Card className="flex h-full flex-col justify-between gap-4 p-5 lg:col-span-8">
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-primary/25 bg-primary/10 text-primary">
                  <ActiveIcon className="h-4 w-4" />
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-foreground">{activeGuide.label}</h3>
                  <p className="text-[11px] text-muted-foreground">{activeGuide.subtitle}</p>
                </div>
              </div>
              <div className="flex items-center gap-1.5 font-mono text-[10px]">
                <Badge variant="outline">{activeGuide.flowSource}</Badge>
                <span className="text-primary">→</span>
                <Badge variant="outline" className="border-primary/30 bg-primary/10 text-primary">
                  :4000/v1
                </Badge>
                <span className="text-primary">→</span>
                <Badge variant="outline">{activeGuide.flowRoute}</Badge>
              </div>
            </div>

            <div className="space-y-3">
              {activeGuide.steps.map((s) => (
                <StepRow key={s.num} num={s.num} title={s.title} body={s.body} />
              ))}
            </div>
          </div>

          <div className="rounded-xl border border-border/70 bg-muted/30 p-4">
            <div className="mb-2.5 flex items-center justify-between">
              <Badge variant="outline" className="font-mono text-[10px]">
                <ActiveIcon className="mr-1 h-3 w-3" />
                {activeGuide.badgeLabel}
              </Badge>
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={() => copyText(activeGuide.snippet, activeGuide.copyLabel)}
              >
                <Copy className="h-3.5 w-3.5" />
                Copy
              </Button>
            </div>
            <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-foreground/85">
              {activeGuide.snippet}
            </pre>
          </div>
        </Card>
      </div>
    </div>
  );
}
