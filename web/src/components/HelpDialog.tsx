import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import type { TabId } from "@/lib/api";

interface HelpDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  activeTab: TabId;
}

type HelpSection = TabId | "login";

const HELP_SECTIONS: Record<
  HelpSection,
  { title: string; summary: string; items: Array<{ name: string; desc: string }> }
> = {
  home: {
    title: "Platform Overview",
    summary: "Interactive local routing pipeline and quick links to every cockpit feature.",
    items: [
      {
        name: "Live Routing Pipeline",
        desc: "Click any stage (IDE Clients -> ORP Guard -> Master Brain -> Smart Routes) to inspect how requests are protected and routed.",
      },
      {
        name: "Feature Hub",
        desc: "Jump directly into Chat, Top Picks, Usage & Budget, Smart Routes, IDE Setup, or Doctor & Logs.",
      },
    ],
  },
  login: {
    title: "Initial Login & Setup",
    summary: "Connect your browser and IDE to your local loopback gateway.",
    items: [
      {
        name: "Auto-Connect (.env)",
        desc: "If GATEWAY_API_KEY is set in .env (not placeholder), the Web UI connects automatically on 127.0.0.1:4000.",
      },
      {
        name: "Manual Connect",
        desc: "Run `uv run orp-gateway init`, copy GATEWAY_API_KEY from .env, paste it in the top bar, and click Connect.",
      },
      {
        name: "Ctrl+K / ⌘K",
        desc: "Open the command palette anywhere to jump between tabs or toggle Dark/Light theme.",
      },
    ],
  },
  chat: {
    title: "Chat",
    summary: "Run parallel chats, inspect live token pricing, attach repo context, and manage worktrees.",
    items: [
      {
        name: "Model Selector & Sync Models",
        desc: "Choose a smart routing profile or categorized OpenRouter model; click Sync Models to load live USD/INR prices.",
      },
      {
        name: "Active Model Info Strip",
        desc: "Displays exact input/output price per 1M tokens in USD/INR, context size, level, and capability pills (Vision/Text-only, Tools, Reasoning).",
      },
      {
        name: "Uploads, @ Mentions & Rules",
        desc: "Upload files/images, auto-fold long .md pastes, type @ for inline file/diff autocomplete, / for prompts, and toggle Rules: AGENTS.md.",
      },
      {
        name: ".code-workspace & Worktrees",
        desc: "Import/export VS Code & Antigravity .code-workspace files, bind chats to .worktrees/<task>, and run pytest-gated merges.",
      },
    ],
  },
  spend: {
    title: "Usage & Budget",
    summary: "Monitor and adjust your monthly budget cap, cross-verify OpenRouter spend, and inspect reliability.",
    items: [
      {
        name: "$ USD / ₹ INR Toggle",
        desc: "Converts all monthly KPIs, daily charts, role/model breakdowns, and ledger rows.",
      },
      {
        name: "Request Spend Ledger",
        desc: "Searchable 30d/60d per-call table with OpenRouter generation_id, CSV/JSON export, and 60d pruning.",
      },
      {
        name: "Reliability & Burn Rate",
        desc: "Shows daily burn rate, projected 30d spend, avg/p95 latency, error %, fallback %, and client/mode split.",
      },
      {
        name: "Budget & Presets",
        desc: "Click Budget to adjust monthly soft/hard USD caps live (with Starter/Solo/Pro/Team presets) without resetting spend.",
      },
      {
        name: "Sync Balance & Telegram",
        desc: "Reconciles local SQLite against live /api/v1/key and sends one-way Telegram alerts/digests.",
      },
    ],
  },
  brain: {
    title: "Models (Top Picks & All Models)",
    summary: "Discover and rank live OpenRouter models across Code, Chat, Image, Audio, Video, and Free ($0).",
    items: [
      {
        name: "Weighted Ranking",
        desc: "Combines Paper Prior (35%), Local UCB1/Smoke Reliability (35%), Capabilities (15%), and Cost Efficiency (15%).",
      },
      {
        name: "Refresh Catalog",
        desc: "Fetches live OpenRouter models and updates Top-5 picks across all categories and Chat Playground.",
      },
      {
        name: "Use in Chat",
        desc: "Selects any Top-5 model and jumps straight to Chat Playground with live USD/INR pricing.",
      },
    ],
  },
  profiles: {
    title: "Smart Routes (Route Rules & Model Testing)",
    summary: "Inspect routing profiles, test candidate models, and review telemetry-driven UCB1 rankings.",
    items: [
      {
        name: "Virtual Routing Profiles",
        desc: "Displays config/profiles.yaml primary models, fallbacks, and max_tokens ceilings.",
      },
      {
        name: "Run Smoke Test",
        desc: "Runs the 4-case validation (tool_call, diff_edit, json_mode, reasoning) before promoting a model.",
      },
      {
        name: "UCB1 Bandit Rankings",
        desc: "Ranks vetted candidates per role using historical success, fallback, loop, and cost telemetry.",
      },
    ],
  },
  ide: {
    title: "IDE Setup",
    summary: "Connect VS Code, Claude Code, Hermes, or any OpenAI/Anthropic SDK to your local gateway.",
    items: [
      {
        name: "Connect VS Code, Claude Code & Hermes",
        desc: "Copy endpoints for Roo Code, Continue, Claude Code (/v1/messages), and Hermes Agent—with outbound secret redaction active.",
      },
    ],
  },
  logs: {
    title: "Doctor & Logs",
    summary: "Verify local environment health and audit Loop Guard and request logs.",
    items: [
      {
        name: "Run Doctor",
        desc: "Checks Python >= 3.11, .env keys, port 4000, and writable SQLite/log directories.",
      },
      {
        name: "Loop Guard & Request Logs",
        desc: "Paginated metadata-only request logs and 3-repeat loop escalation/halt events.",
      },
    ],
  },
};

export function HelpDialog({ open, onOpenChange, activeTab }: HelpDialogProps) {
  const [section, setSection] = useState<HelpSection>(activeTab);

  // Keep selected help section aligned when opened for a different tab
  const current = HELP_SECTIONS[section] ?? HELP_SECTIONS[activeTab];

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) setSection(activeTab);
        onOpenChange(next);
      }}
    >
      <DialogContent aria-label="ORP Gateway help guide" className="max-w-xl p-5 space-y-3">
        <div className="flex items-center justify-between border-b border-border pb-2">
          <div>
            <h2 className="text-sm font-semibold">ORP Gateway — Page Help Guide</h2>
            <p className="text-[11px] text-muted-foreground">{current.summary}</p>
          </div>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {(
            [
              ["chat", "Chat"],
              ["spend", "FinOps"],
              ["brain", "Model Brain"],
              ["profiles", "Profiles"],
              ["ide", "Guard & IDE"],
              ["login", "Initial Login"],
            ] as Array<[HelpSection, string]>
          ).map(([id, label]) => (
            <Button
              key={id}
              variant={section === id ? "secondary" : "outline"}
              size="sm"
              className="h-7 px-2.5 text-xs"
              onClick={() => setSection(id)}
            >
              {label}
            </Button>
          ))}
        </div>

        <div className="space-y-2 max-h-80 overflow-y-auto pr-1">
          {current.items.map((item) => (
            <div
              key={item.name}
              className="rounded-md border border-border bg-muted/40 p-2.5 text-xs space-y-0.5"
            >
              <div className="font-semibold text-foreground">{item.name}</div>
              <p className="text-muted-foreground leading-relaxed">{item.desc}</p>
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
