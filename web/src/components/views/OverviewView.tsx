import { useState } from "react";
import {
  Activity,
  ArrowRight,
  Brain,
  Coins,
  Cpu,
  Layers,
  MessageSquare,
  ShieldCheck,
  Sparkles,
  Terminal,
} from "lucide-react";
import { PageHeader } from "@/components/ui/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatCost, type CurrencyCode, type HealthResponse, type TabId } from "@/lib/api";

interface OverviewViewProps {
  health: HealthResponse | null;
  currency: CurrencyCode;
  modelCount: number;
  onNavigate: (tab: TabId) => void;
}

const PIPELINE_NODES = [
  {
    id: "clients",
    step: "01",
    title: "IDE & CLI Clients",
    subtitle: "VS Code · Claude Code · OpenCode",
    detail: "OpenAI & Anthropic compatible local endpoints on http://127.0.0.1:4000/v1.",
    target: "ide" as TabId,
    cta: "Open IDE Setup",
  },
  {
    id: "guard",
    step: "02",
    title: "ORP Guard & Cap",
    subtitle: "Secret Firewall · Monthly Cap · Loop Guard",
    detail: "Redacts leaked secrets outbound, enforces your monthly budget cap, and stops infinite loops.",
    target: "spend" as TabId,
    cta: "View Usage & Budget",
  },
  {
    id: "brain",
    step: "03",
    title: "Master Brain",
    subtitle: "Top-5 Ranker · :free · :nitro · :floor",
    detail: "Weighted scoring across 6 categories with live Trading Comparison Charts and reliability telemetry.",
    target: "brain" as TabId,
    cta: "Explore Models",
  },
  {
    id: "routes",
    step: "04",
    title: "Smart Routes",
    subtitle: "Auto-Pick · Fallback Rotation",
    detail: "Routes coding, reasoning, and :free traffic with automatic cooldowns and 4-case verification.",
    target: "profiles" as TabId,
    cta: "Configure Routes",
  },
] as const;

export function OverviewView({ health, currency, modelCount, onNavigate }: OverviewViewProps) {
  const [activeNode, setActiveNode] = useState<(typeof PIPELINE_NODES)[number]["id"]>("guard");
  const selected = PIPELINE_NODES.find((n) => n.id === activeNode) ?? PIPELINE_NODES[1];

  const spent = formatCost(health?.month_spend_usd ?? 0, currency);
  const cap = formatCost(health?.monthly_cap_usd ?? 15, currency);

  const cards = [
    {
      icon: MessageSquare,
      title: "Multi-Chat & Prompt Optimizer",
      desc: "Stream responses from 600+ models, attach @File / @Git Diff context, and optimize prompts for $0.",
      tab: "chat" as TabId,
      badge: "Workspace",
    },
    {
      icon: Brain,
      title: "Master Brain & Trading Chart",
      desc: "Compare Top-5 models per category, inspect sticky-sidebar model specs, and use :nitro / :floor routes.",
      tab: "brain" as TabId,
      badge: `${modelCount || "600+"} Models`,
    },
    {
      icon: Coins,
      title: "Usage & Budget FinOps",
      desc: `Live monthly spend (${spent} / ${cap}), 14-day SVG trend, workspace breakdown, and CSV/JSON export.`,
      tab: "spend" as TabId,
      badge: "Hard Cap",
    },
    {
      icon: Layers,
      title: "Smart Routes & Verification",
      desc: "Edit profiles.yaml live, rotate :free fallbacks on 429, and run 4-case model verification checks.",
      tab: "profiles" as TabId,
      badge: `${health?.profiles_loaded ?? 0} Profiles`,
    },
    {
      icon: Terminal,
      title: "Zero-Clone IDE & Daemon Setup",
      desc: "Run orp-gateway setup once as an OS daemon and connect Roo Code, Claude Code, OpenCode, or Cursor.",
      tab: "ide" as TabId,
      badge: ":4000/v1",
    },
    {
      icon: ShieldCheck,
      title: "Doctor, Loop Guard & Logs",
      desc: "Inspect outbound secret redactions, loop-guard events, and live gateway diagnostics in real time.",
      tab: "logs" as TabId,
      badge: health?.status === "ok" ? "Healthy" : "Check",
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Platform Overview"
        badge="Local Cockpit"
        description="Interactive architecture tour and feature hub for your local ORP Gateway daemon."
        actions={
          <Button size="sm" onClick={() => onNavigate("chat")} className="gap-1.5">
            Open Chat <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        }
      />

      {/* n8n-style interactive pipeline */}
      <section className="rounded-xl border border-border bg-card p-4 md:p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
            <Sparkles className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
            Live Local Routing Pipeline
          </div>
          <Badge variant="outline" className="font-mono text-[11px]">
            <Activity className="mr-1 h-3 w-3 text-emerald-500" />
            {spent} / {cap} used this month
          </Badge>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {PIPELINE_NODES.map((node) => {
            const isSelected = node.id === activeNode;
            return (
              <button
                key={node.id}
                type="button"
                onClick={() => setActiveNode(node.id)}
                className={`rounded-lg border p-3.5 text-left transition ${
                  isSelected
                    ? "border-emerald-500/70 bg-emerald-500/10"
                    : "border-border bg-background/60 hover:border-foreground/30"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono text-[10px] text-muted-foreground">{node.step}</span>
                  <Cpu className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                </div>
                <div className="mt-2 text-xs font-semibold text-foreground">{node.title}</div>
                <div className="mt-0.5 text-[11px] text-muted-foreground">{node.subtitle}</div>
              </button>
            );
          })}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-muted/40 px-3.5 py-2.5 text-xs">
          <div className="text-muted-foreground">
            <span className="font-semibold text-foreground">{selected.title}:</span>{" "}
            {selected.detail}
          </div>
          <Button variant="outline" size="sm" onClick={() => onNavigate(selected.target)}>
            {selected.cta}
          </Button>
        </div>
      </section>

      {/* Feature Bento Grid */}
      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {cards.map((card) => {
          const Icon = card.icon;
          return (
            <button
              key={card.title}
              type="button"
              onClick={() => onNavigate(card.tab)}
              className="group rounded-xl border border-border bg-card p-4 text-left transition hover:border-emerald-500/50"
            >
              <div className="flex items-center justify-between">
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
                  <Icon className="h-4 w-4" />
                </div>
                <Badge variant="secondary" className="font-mono text-[10px]">
                  {card.badge}
                </Badge>
              </div>
              <div className="mt-3 flex items-center justify-between">
                <h3 className="text-sm font-semibold text-foreground">{card.title}</h3>
                <ArrowRight className="h-3.5 w-3.5 text-muted-foreground transition group-hover:translate-x-0.5 group-hover:text-emerald-500" />
              </div>
              <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">{card.desc}</p>
            </button>
          );
        })}
      </section>
    </div>
  );
}
