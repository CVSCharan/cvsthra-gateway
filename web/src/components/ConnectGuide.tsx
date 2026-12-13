import { Code2, Copy, Terminal } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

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

function MiniFlowSvg({ source, route }: { source: string; route: string }) {
  return (
    <svg
      viewBox="0 0 360 40"
      className="h-10 w-full rounded-md border border-border/60 bg-background/60"
      role="img"
      aria-label={`${source} to ${route} flow`}
    >
      <rect x="6" y="7" width="108" height="26" rx="6" className="fill-card stroke-border" />
      <text x="60" y="23" textAnchor="middle" className="fill-foreground text-[10px] font-mono">
        {source}
      </text>
      <path d="M118 20 H148" stroke="var(--primary)" strokeWidth="1.5" strokeDasharray="3 2" />
      <rect x="150" y="7" width="76" height="26" rx="6" className="fill-card" stroke="var(--primary)" strokeOpacity="0.6" />
      <text x="188" y="23" textAnchor="middle" className="fill-primary text-[10px] font-mono font-semibold">
        :4000/v1
      </text>
      <path d="M230 20 H258" stroke="var(--primary)" strokeWidth="1.5" />
      <rect x="260" y="7" width="94" height="26" rx="6" className="fill-card stroke-border" />
      <text x="307" y="23" textAnchor="middle" className="fill-muted-foreground text-[10px] font-mono">
        {route}
      </text>
    </svg>
  );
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

export function ConnectGuide() {
  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1.5">
          <CardTitle>How to Connect Any Client</CardTitle>
          <CardDescription>
            Every IDE, CLI harness, and SDK shares your local monthly budget cap and Loop Guard.
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-2">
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
      </CardHeader>

      <CardContent className="space-y-5">
        <div className="overflow-x-auto rounded-lg border border-border/70 bg-muted/25 p-3">
          <svg
            viewBox="0 0 760 120"
            className="mx-auto h-auto w-full max-w-3xl"
            role="img"
            aria-label="ORP Gateway routing flow diagram"
          >
            <rect x="10" y="16" width="190" height="88" rx="10" className="fill-card stroke-border" />
            <text x="26" y="42" className="fill-foreground text-[12px] font-semibold">
              Your Clients
            </text>
            <text x="26" y="62" className="fill-muted-foreground text-[10px] font-mono">
              • VS Code (Roo / Continue)
            </text>
            <text x="26" y="78" className="fill-muted-foreground text-[10px] font-mono">
              • Hermes Agent CLI
            </text>
            <text x="26" y="94" className="fill-muted-foreground text-[10px] font-mono">
              • cURL / OpenAI SDK
            </text>

            <path
              d="M204 60 H266"
              stroke="var(--primary)"
              strokeWidth="2"
              strokeDasharray="4 3"
              strokeLinecap="round"
            />
            <circle cx="266" cy="60" r="3.5" fill="var(--primary)" />

            <rect
              x="272"
              y="12"
              width="228"
              height="96"
              rx="10"
              className="fill-card"
              stroke="var(--primary)"
              strokeOpacity="0.6"
              strokeWidth="1.5"
            />
            <text x="290" y="38" className="fill-foreground text-[12px] font-semibold">
              ORP Gateway (127.0.0.1:4000)
            </text>
            <text x="290" y="57" className="fill-muted-foreground text-[10px] font-mono">
              1. Bearer Auth (GATEWAY_API_KEY)
            </text>
            <text x="290" y="73" className="fill-muted-foreground text-[10px] font-mono">
              2. Budget Cap + Loop Guard
            </text>
            <text x="290" y="89" className="fill-muted-foreground text-[10px] font-mono">
              3. Prompt Cache + SQLite Ledger
            </text>

            <path
              d="M504 60 H564"
              stroke="var(--primary)"
              strokeWidth="2"
              strokeLinecap="round"
            />
            <circle cx="564" cy="60" r="3.5" fill="var(--primary)" />

            <rect x="570" y="20" width="180" height="80" rx="10" className="fill-card stroke-border" />
            <text x="588" y="48" className="fill-foreground text-[12px] font-semibold">
              OpenRouter API
            </text>
            <text x="588" y="67" className="fill-muted-foreground text-[10px] font-mono">
              Vetted Coding &amp; Reasoning
            </text>
            <text x="588" y="83" className="fill-muted-foreground text-[10px] font-mono">
              + $0 Free Tier Models
            </text>
          </svg>
        </div>

        <Tabs defaultValue="cli">
          <TabsList className="flex-wrap h-auto">
            <TabsTrigger value="cli">
              <Terminal className="mr-1.5 h-3.5 w-3.5" />
              CLI &amp; Daemon
            </TabsTrigger>
            <TabsTrigger value="roo">VS Code · Roo Code</TabsTrigger>
            <TabsTrigger value="continue">VS Code · Continue</TabsTrigger>
            <TabsTrigger value="claude">Claude Code</TabsTrigger>
            <TabsTrigger value="opencode">OpenCode · Codex</TabsTrigger>
            <TabsTrigger value="mcp">Cursor · Antigravity · MCP</TabsTrigger>
            <TabsTrigger value="hermes">Hermes Agent</TabsTrigger>
            <TabsTrigger value="sdk">cURL / OpenAI SDK</TabsTrigger>
          </TabsList>

          <TabsContent value="cli" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="orp-gateway setup" route="OS Daemon :4000" />
              <StepRow
                num="01"
                title="Install Globally Without Cloning"
                body="Install once via uv tool install — works from any project directory just like gh."
              />
              <StepRow
                num="02"
                title="Run orp-gateway setup (Background Daemon)"
                body="Saves ~/.config/orp-gateway/.env (0600) and starts launchd / systemd / Task Scheduler so you can close your terminal."
              />
              <StepRow
                num="03"
                title="Optional: orp-cloud CLI for Remote Runs"
                body="Dispatch tasks with orp-cloud run when your laptop is off and approve diffs via orp-cloud approve."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  <Terminal className="mr-1 h-3 w-3" />
                  Zero-Clone CLI &amp; Daemon
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(CLI_DAEMON_SNIPPET, "CLI & Daemon setup")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {CLI_DAEMON_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="roo" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="Roo Code" route="router/coding" />
              <StepRow
                num="01"
                title="Open Roo Code / Cline API Settings"
                body="Set API Provider to OpenAI Compatible."
              />
              <StepRow
                num="02"
                title="Enter Local Gateway URL & Key"
                body="Use http://127.0.0.1:4000/v1 and your GATEWAY_API_KEY from .env."
              />
              <StepRow
                num="03"
                title="Assign Mode Profiles"
                body="Map Architect → router/plan, Code → router/coding, Ask → router/fast."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  <Code2 className="mr-1 h-3 w-3" />
                  Roo Code Settings
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(ROO_SNIPPET, "Roo Code settings")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {ROO_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="continue" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="Continue FIM" route="autocomplete" />
              <StepRow
                num="01"
                title="Open Continue Config"
                body="Edit ~/.continue/config.yaml in VS Code."
              />
              <StepRow
                num="02"
                title="Point Tab Autocomplete to router/autocomplete"
                body="Keeps inline FIM completions fast and separated from multi-file coding."
              />
              <StepRow
                num="03"
                title="Save & Reload Window"
                body="Requests appear automatically in FinOps Spend."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  ~/.continue/config.yaml
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(CONTINUE_SNIPPET, "Continue config")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {CONTINUE_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="claude" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="Claude Code" route="/v1/messages" />
              <StepRow
                num="01"
                title="Set ANTHROPIC_BASE_URL & Auth Token"
                body="ORP Gateway natively translates Anthropic /v1/messages (streaming & tool_use)."
              />
              <StepRow
                num="02"
                title="Run Claude Code Against Any Profile"
                body="Use router/coding, router/plan, or router/auto with full Loop Guard & Budget Cap."
              />
              <StepRow
                num="03"
                title="Outbound Secret Firewall Active"
                body="Accidental sk-/ghp_/AKIA tokens are automatically redacted before leaving localhost."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  Claude Code CLI
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(CLAUDE_CODE_SNIPPET, "Claude Code env")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {CLAUDE_CODE_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="opencode" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="OpenCode / Codex" route="/v1/responses" />
              <StepRow
                num="01"
                title="Add opencode.json Provider"
                body="Point OpenCode's @ai-sdk/openai-compatible provider to http://127.0.0.1:4000/v1."
              />
              <StepRow
                num="02"
                title="Supports /v1/chat/completions & /v1/responses"
                body="Codex CLI and modern OpenAI SDKs work natively with streaming, tool calls, and budget caps."
              />
              <StepRow
                num="03"
                title="Optional Local MCP Tools"
                body="Attach `uv run orp-gateway mcp` so OpenCode can check remaining budget or create worktrees."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  opencode.json / Codex CLI
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(OPENCODE_SNIPPET, "OpenCode config")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {OPENCODE_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="mcp" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="Cursor / Antigravity" route="orp-gateway mcp" />
              <StepRow
                num="01"
                title="Register Stdio MCP Server"
                body="Add orp-gateway mcp to mcp_config.json to expose live budget, Master Brain Top-5, and worktree tools."
              />
              <StepRow
                num="02"
                title="Optional: Custom OpenAI Base URL"
                body="Point Cursor or Windsurf custom models to http://127.0.0.1:4000/v1 with router/coding."
              />
              <StepRow
                num="03"
                title="Protected by Local Budget & Secret Guard"
                body="All tool calls share your $15/mo hard cap and outbound secret redaction."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  mcp_config.json / Base URL
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(MCP_IDE_SNIPPET, "MCP & Cursor config")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {MCP_IDE_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="hermes" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="Hermes CLI" route="worktree + cap" />
              <StepRow
                num="01"
                title="Export Local Gateway Env"
                body="Hermes only ever sees GATEWAY_API_KEY—your OpenRouter key stays in .env."
              />
              <StepRow
                num="02"
                title="Launch Inside a Worktree (Recommended)"
                body="Create a branch in Chat → Worktrees, cd .worktrees/<task>, then run Hermes."
              />
              <StepRow
                num="03"
                title="Review & Merge via pytest"
                body="Inspect diff and run Test & Merge from Chat → Worktrees."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  Hermes CLI
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(HERMES_SNIPPET, "Hermes commands")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {HERMES_SNIPPET}
              </pre>
            </div>
          </TabsContent>

          <TabsContent value="sdk" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-border/70 bg-muted/20 p-4">
              <MiniFlowSvg source="SDK / cURL" route="router/auto" />
              <StepRow
                num="01"
                title="Use Any OpenAI-Compatible Client"
                body="Works with OpenAI Python/JS SDKs, Aider, OpenCode, or cURL."
              />
              <StepRow
                num="02"
                title="Pass Optional Attribution Headers"
                body="Add X-Orp-Session-Id, X-Orp-Task-Id, or X-Orp-Mode for per-tool FinOps breakdowns."
              />
              <StepRow
                num="03"
                title="Verify with Doctor"
                body="Run Environment Doctor below if you see connection or auth errors."
              />
            </div>
            <div className="relative rounded-lg border border-border/70 bg-background/70 p-4">
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="outline" className="font-mono text-[10px]">
                  cURL / SDK
                </Badge>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => copyText(SDK_SNIPPET, "cURL snippet")}
                >
                  <Copy className="h-3.5 w-3.5" />
                  Copy
                </Button>
              </div>
              <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-muted-foreground">
                {SDK_SNIPPET}
              </pre>
            </div>
          </TabsContent>
        </Tabs>
      </CardContent>
    </Card>
  );
}
