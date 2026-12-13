import { Suspense, lazy, useEffect, useState } from "react";
import { Command } from "cmdk";
import {
  Activity,
  BarChart3,
  Bell,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FlaskConical,
  HelpCircle,
  Home,
  KeyRound,
  Layers,
  LayoutDashboard,
  ListFilter,
  ListOrdered,
  Loader2,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  Palette,
  Plus,
  RefreshCw,
  Route,
  Scale,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  SquarePen,
  Sun,
  Terminal,
  Trash2,
  XCircle,
} from "lucide-react";
import { Toaster } from "sonner";
import { ErrorBoundary } from "@/components/ErrorBoundary";
import { HelpDialog } from "@/components/HelpDialog";
import { OrpLogo } from "@/components/OrpLogo";
import { SettingsDialog } from "@/components/SettingsDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { ChatView } from "@/components/views/ChatView";

const OverviewView = lazy(() =>
  import("@/components/views/OverviewView").then((m) => ({ default: m.OverviewView })),
);
const FinOpsView = lazy(() =>
  import("@/components/views/FinOpsView").then((m) => ({ default: m.FinOpsView })),
);
const CatalogBrainView = lazy(() =>
  import("@/components/views/CatalogBrainView").then((m) => ({ default: m.CatalogBrainView })),
);
const ProfilesView = lazy(() =>
  import("@/components/views/ProfilesView").then((m) => ({ default: m.ProfilesView })),
);
const GuardIdeView = lazy(() =>
  import("@/components/views/GuardIdeView").then((m) => ({ default: m.GuardIdeView })),
);
import {
  formatCost,
  setStoredKey,
  type BrainSubTab,
  type ProfilesSubTab,
  type SpendSubTab,
  type TabId,
} from "@/lib/api";
import { GatewayProvider } from "@/lib/GatewayContext";
import { useGateway } from "@/lib/useGateway";

const NAV_ITEMS: Array<{ id: TabId; label: string; icon: typeof MessageSquare }> = [
  { id: "home", label: "Overview", icon: Home },
  { id: "chat", label: "Chat", icon: MessageSquare },
  { id: "spend", label: "Usage & Budget", icon: Activity },
  { id: "brain", label: "Models", icon: Brain },
  { id: "profiles", label: "Smart Routes", icon: Layers },
  { id: "ide", label: "IDE Setup", icon: Terminal },
  { id: "logs", label: "Doctor & Logs", icon: ShieldCheck },
];

const SPEND_SUB_ITEMS: Array<{ id: SpendSubTab; label: string; icon: typeof LayoutDashboard }> = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "ledger", label: "Request Log", icon: ListOrdered },
  { id: "insights", label: "Analytics", icon: BarChart3 },
];

const BRAIN_SUB_ITEMS: Array<{ id: BrainSubTab; label: string; icon: typeof Sparkles }> = [
  { id: "top", label: "Top Picks", icon: Sparkles },
  { id: "catalog", label: "All Models", icon: ListFilter },
  { id: "compare", label: "Compare", icon: Scale },
];

const PROFILES_SUB_ITEMS: Array<{ id: ProfilesSubTab; label: string; icon: typeof Route }> = [
  { id: "routes", label: "Route Rules", icon: Route },
  { id: "testing", label: "Model Testing", icon: FlaskConical },
];

export default function App() {
  return (
    <GatewayProvider>
      <GatewayShell />
    </GatewayProvider>
  );
}

function GatewayShell() {
  const {
    tab,
    setTab,
    spendSubTab,
    setSpendSubTab,
    brainSubTab,
    setBrainSubTab,
    profilesSubTab,
    setProfilesSubTab,
    currency,
    apiKey,
    setApiKey,
    keyInput,
    setKeyInput,
    connected,
    connecting,
    health,
    spend,
    daily,
    profiles,
    events,
    rankings,
    freeModels,
    masterBrain,
    setMasterBrain,
    worktrees,
    activeChatId,
    setActiveChatId,
    savedChats,
    selectChat,
    newChat,
    deleteChat,
    selectedChatModel,
    setSelectedChatModel,
    refreshAll,
    refreshFreeModels,
    parallel,
  } = useGateway();
  const [sidebarOpen, setSidebarOpen] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 768 : true,
  );
  const [cmdOpen, setCmdOpen] = useState(false);
  const [dark, setDark] = useState(() => localStorage.getItem("orp_theme") !== "light");
  const [themePreset, setThemePreset] = useState<"emerald" | "slate" | "amber">(() => {
    const saved = localStorage.getItem("orp_theme_preset");
    return saved === "slate" || saved === "amber" ? saved : "emerald";
  });
  const [notifOpen, setNotifOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [showKeyEdit, setShowKeyEdit] = useState(false);
  const [expandedMenu, setExpandedMenu] = useState<TabId | null>(() =>
    tab === "spend" || tab === "brain" || tab === "profiles" ? tab : null,
  );

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("orp_theme", dark ? "dark" : "light");
  }, [dark]);

  useEffect(() => {
    document.documentElement.dataset.theme = themePreset;
    localStorage.setItem("orp_theme_preset", themePreset);
  }, [themePreset]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((o) => !o);
      } else if ((e.metaKey || e.ctrlKey) && e.key === ",") {
        e.preventDefault();
        setSettingsOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function handleConnect() {
    const clean = keyInput.trim();
    sessionStorage.removeItem("orp_manual_disconnect");
    setStoredKey(clean);
    setApiKey(clean);
    setShowKeyEdit(false);
    void refreshAll(clean);
  }

  function handleDisconnect() {
    sessionStorage.setItem("orp_manual_disconnect", "1");
    setStoredKey("");
    setApiKey("");
    setKeyInput("");
    setShowKeyEdit(false);
    void refreshAll("");
  }

  const activeNav = NAV_ITEMS.find((n) => n.id === tab);
  const unreadCount = parallel.notifications.filter((n) => !n.read).length;

  return (
    <TooltipProvider delayDuration={200}>
    <div className="flex h-dvh overflow-hidden bg-background text-foreground">
      <Toaster richColors position="bottom-right" />

      {sidebarOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/40 md:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {sidebarOpen && (
        <aside className="fixed inset-y-0 left-0 z-40 flex w-60 shrink-0 flex-col border-r border-border/80 bg-[var(--sidebar)] md:static md:z-auto">
          <div className="flex h-13 items-center justify-between border-b border-border/70 px-4">
            <div className="flex items-center gap-2.5">
              <OrpLogo className="h-7 w-7 shrink-0" />
              <div>
                <div className="text-sm font-semibold tracking-tight">ORP Gateway</div>
                <div className="text-[10px] font-mono text-muted-foreground">127.0.0.1:4000</div>
              </div>
            </div>
            <Badge variant="outline" className="font-mono text-[10px]">
              v0.5
            </Badge>
          </div>

          <div className="p-2.5">
            <div className="px-1.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
              Gateway
            </div>
            <nav className="space-y-1">
              {NAV_ITEMS.filter((item) => item.id !== "chat").map((item) => {
                const Icon = item.icon;
                const active = tab === item.id;
                const subItems =
                  item.id === "spend"
                    ? SPEND_SUB_ITEMS
                    : item.id === "brain"
                      ? BRAIN_SUB_ITEMS
                      : item.id === "profiles"
                        ? PROFILES_SUB_ITEMS
                        : null;
                const isExpanded = Boolean(subItems && expandedMenu === item.id);
                return (
                  <div key={item.id} className="space-y-1">
                    <Button
                      variant={active ? "secondary" : "ghost"}
                      size="sm"
                      aria-expanded={subItems ? isExpanded : undefined}
                      onClick={() => {
                        if (subItems) {
                          if (active) {
                            setExpandedMenu((prev) => (prev === item.id ? null : item.id));
                          } else {
                            setTab(item.id);
                            setExpandedMenu(item.id);
                            if (window.innerWidth < 768) setSidebarOpen(false);
                          }
                        } else {
                          setTab(item.id);
                          setExpandedMenu(null);
                          if (window.innerWidth < 768) setSidebarOpen(false);
                        }
                      }}
                      className={
                        active
                          ? "w-full justify-start gap-2.5 border border-primary/25 bg-primary/10 text-xs font-medium text-foreground hover:bg-primary/15"
                          : "w-full justify-start gap-2.5 text-xs font-medium text-muted-foreground hover:text-foreground"
                      }
                    >
                      <Icon className={`h-4 w-4 shrink-0 ${active ? "text-primary" : ""}`} />
                      <span className="flex-1 truncate text-left">{item.label}</span>
                      {subItems &&
                        (isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                        ))}
                    </Button>
                    {subItems && isExpanded && (
                      <div className="ml-4 space-y-0.5 border-l border-border pl-2">
                        {subItems.map((sub) => {
                          const SubIcon = sub.icon;
                          const subActive =
                            active &&
                            (item.id === "spend"
                              ? spendSubTab === sub.id
                              : item.id === "brain"
                                ? brainSubTab === sub.id
                                : profilesSubTab === sub.id);
                          return (
                            <Button
                              key={sub.id}
                              variant={subActive ? "secondary" : "ghost"}
                              size="sm"
                              onClick={() => {
                                setTab(item.id);
                                setExpandedMenu(item.id);
                                if (item.id === "spend") {
                                  setSpendSubTab(sub.id as SpendSubTab);
                                } else if (item.id === "brain") {
                                  setBrainSubTab(sub.id as BrainSubTab);
                                } else {
                                  setProfilesSubTab(sub.id as ProfilesSubTab);
                                }
                                if (window.innerWidth < 768) setSidebarOpen(false);
                              }}
                              className={`h-7 w-full justify-start gap-2 px-2 text-[11px] ${
                                subActive
                                  ? "font-medium text-primary"
                                  : "text-muted-foreground hover:text-foreground"
                              }`}
                            >
                              <SubIcon className="h-3.5 w-3.5" />
                              {sub.label}
                            </Button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}
            </nav>
          </div>

          <div className="flex min-h-0 flex-1 flex-col border-t border-border/70 px-2.5 pt-2.5 pb-2">
            <Button
              variant={tab === "chat" ? "secondary" : "default"}
              size="sm"
              onClick={() => {
                newChat();
                if (window.innerWidth < 768) setSidebarOpen(false);
              }}
              className={
                tab === "chat"
                  ? "mb-2.5 w-full justify-start gap-2 border border-primary/25 bg-primary/10 text-xs font-medium text-foreground hover:bg-primary/15"
                  : "mb-2.5 w-full justify-start gap-2 text-xs font-medium"
              }
            >
              <SquarePen className={`h-4 w-4 shrink-0 ${tab === "chat" ? "text-primary" : ""}`} />
              New Chat
            </Button>
            <div className="flex items-center justify-between px-1">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                Recent Chats
              </span>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="New chat"
                    onClick={() => {
                      newChat();
                      if (window.innerWidth < 768) setSidebarOpen(false);
                    }}
                    className="h-6 w-6 text-muted-foreground hover:text-foreground"
                  >
                    <Plus className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>New chat</TooltipContent>
              </Tooltip>
            </div>
            <div className="mt-1.5 flex-1 space-y-0.5 overflow-y-auto pr-0.5">
              {savedChats.length === 0 ? (
                <p className="px-2 py-2 text-[11px] text-muted-foreground/80">
                  No saved chats yet.
                </p>
              ) : (
                savedChats.map((c) => {
                  const isChatActive = tab === "chat" && activeChatId === c.id;
                  const isStreaming = Boolean(parallel.streamingSessions[c.id]);
                  return (
                    <div
                      key={c.id}
                      className={`group flex items-center gap-1 rounded-md px-2 py-1.5 text-xs transition-colors ${
                        isChatActive
                          ? "bg-primary/10 font-medium text-foreground"
                          : "text-muted-foreground hover:bg-accent/60 hover:text-foreground"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          void selectChat(c.id);
                          if (window.innerWidth < 768) setSidebarOpen(false);
                        }}
                        className="flex min-w-0 flex-1 items-center gap-2 text-left"
                      >
                        {isStreaming ? (
                          <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-primary" />
                        ) : (
                          <MessageSquare className="h-3 w-3 shrink-0 opacity-60" />
                        )}
                        <span className="truncate">{c.title || c.id}</span>
                      </button>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`Delete ${c.title || c.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void deleteChat(c.id);
                        }}
                        className="h-5 w-5 shrink-0 opacity-0 transition-opacity group-hover:opacity-100 text-muted-foreground hover:text-destructive"
                      >
                        <Trash2 className="h-3 w-3" />
                      </Button>
                    </div>
                  );
                })
              )}
            </div>
          </div>

          <div className="border-t border-border/70 p-3 space-y-2.5">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-muted-foreground">Monthly Cap</span>
                <span className="font-mono font-medium">
                  {formatCost(health?.month_spend_usd ?? 0, currency, masterBrain?.usd_inr_rate ?? 84.5)} /{" "}
                  {currency === "INR"
                    ? `₹${Math.round((health?.monthly_cap_usd ?? 15) * (masterBrain?.usd_inr_rate ?? 84.5))}`
                    : `$${health?.monthly_cap_usd ?? 15}`}
                </span>
              </div>
              {(() => {
                const cap = Math.max(0.01, health?.monthly_cap_usd ?? 15);
                const pct = Math.min(100, Math.round(((health?.month_spend_usd ?? 0) / cap) * 100));
                return (
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className={`h-full rounded-full transition-all duration-300 ${
                        pct >= 95
                          ? "bg-destructive"
                          : pct >= 70
                            ? "bg-amber-500"
                            : "bg-primary"
                      }`}
                      style={{ width: `${Math.max(2, pct)}%` }}
                    />
                  </div>
                );
              })()}
            </div>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setCmdOpen(true)}
              className="w-full justify-between px-2.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <span className="inline-flex items-center gap-1.5">
                <Search className="h-3.5 w-3.5" />
                Quick Jump
              </span>
              <kbd className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-mono">Ctrl K</kbd>
            </Button>
          </div>
        </aside>
      )}

      <div className="flex flex-1 flex-col min-w-0 min-h-0 overflow-hidden">
        <header className="flex min-h-13 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/70 bg-background/80 backdrop-blur-md px-3 py-2 sm:px-5">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="ghost"
              size="icon"
              onClick={() => setSidebarOpen((s) => !s)}
              aria-label="Toggle sidebar"
            >
              <Menu className="h-4 w-4" />
            </Button>
            <h1 className="text-sm font-semibold">{activeNav?.label}</h1>
            <Badge variant={health ? "success" : "destructive"} className="font-mono text-[11px]">
              {health
                ? `OK · ${formatCost(health.month_spend_usd, currency, masterBrain?.usd_inr_rate ?? 84.5)}`
                : "Offline"}
            </Badge>
            <Badge variant={connected ? "secondary" : "outline"} className="hidden sm:inline-flex text-[11px]">
              {connected ? "Connected" : "Not connected"}
            </Badge>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
            {parallel.runningJobs.length > 0 && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setNotifOpen(true)}
                className="h-8 gap-1.5 font-mono text-xs"
              >
                <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-500" />
                {parallel.runningJobs.length} running
              </Button>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() => {
                    setNotifOpen(true);
                    parallel.markAllRead();
                  }}
                  aria-label="Notifications"
                  className="relative h-8 w-8"
                >
                  <Bell className="h-4 w-4" />
                  {unreadCount > 0 && (
                    <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-bold text-primary-foreground">
                      {unreadCount}
                    </span>
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>Parallel tasks &amp; background check alerts</TooltipContent>
            </Tooltip>
            {!connected || showKeyEdit ? (
              <>
                <div className="relative flex items-center">
                  <KeyRound className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-muted-foreground" />
                  <Input
                    type="password"
                    value={keyInput}
                    onChange={(e) => setKeyInput(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && handleConnect()}
                    placeholder="GATEWAY_API_KEY"
                    className="h-8 w-32 sm:w-44 md:w-52 pl-8 font-mono text-xs"
                  />
                </div>
                <Button size="sm" disabled={connecting} onClick={handleConnect}>
                  {connecting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  {connecting ? "Connecting..." : "Connect"}
                </Button>
              </>
            ) : (
              <div className="flex items-center gap-1.5">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setShowKeyEdit(true)}
                  className="h-8 gap-1.5 text-xs"
                  title="Change GATEWAY_API_KEY"
                >
                  <KeyRound className="h-3.5 w-3.5 text-emerald-500" />
                  <span className="hidden sm:inline">API Key Set</span>
                </Button>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      variant="outline"
                      size="icon"
                      onClick={handleDisconnect}
                      aria-label="Disconnect"
                      title="Disconnect (clear stored key)"
                      className="h-8 w-8"
                    >
                      <LogOut className="h-3.5 w-3.5" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>Disconnect</TooltipContent>
                </Tooltip>
              </div>
            )}
            {connected && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="outline"
                    size="icon"
                    disabled={connecting}
                    onClick={() => void refreshAll()}
                    aria-label="Refresh telemetry"
                    className="h-8 w-8"
                  >
                    <RefreshCw className={`h-4 w-4 ${connecting ? "animate-spin" : ""}`} />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Refresh spend, profiles, and telemetry</TooltipContent>
              </Tooltip>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() => setSettingsOpen(true)}
                  aria-label="Open settings"
                  className="h-8 w-8"
                >
                  <Settings className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Settings & Defaults (⌘,)</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() => setHelpOpen(true)}
                  aria-label="Help guide"
                  className="h-8 w-8"
                >
                  <HelpCircle className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Open Help Guide</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() =>
                    setThemePreset((p) =>
                      p === "emerald" ? "slate" : p === "slate" ? "amber" : "emerald",
                    )
                  }
                  aria-label="Cycle color theme preset"
                  className="h-8 w-8"
                >
                  <Palette className="h-4 w-4 text-primary" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                Theme preset: {themePreset === "emerald" ? "Obsidian Emerald" : themePreset === "slate" ? "Midnight Slate" : "Amber Studio"} (click to switch)
              </TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() => setDark((d) => !d)}
                  aria-label="Toggle theme"
                  className="h-8 w-8"
                >
                  {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
                </Button>
              </TooltipTrigger>
              <TooltipContent>{dark ? "Switch to Light theme" : "Switch to Dark theme"}</TooltipContent>
            </Tooltip>
          </div>
        </header>

        <main className="flex flex-1 flex-col min-h-0 overflow-y-auto p-3 sm:p-4 md:p-6">
          {!connected && (
            <div className="mb-3 shrink-0 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-card px-4 py-2.5 text-xs">
              <span>
                <strong>Initial Login:</strong> Paste your <code className="rounded bg-muted px-1 py-0.5 font-mono">GATEWAY_API_KEY</code> from <code className="rounded bg-muted px-1 py-0.5 font-mono">.env</code> into the top bar and click <strong>Connect</strong>.
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" size="sm" onClick={() => setTab("ide")}>
                  IDE Setup
                </Button>
                <Button variant="outline" size="sm" onClick={() => setHelpOpen(true)}>
                  <HelpCircle className="h-3.5 w-3.5" />
                  Open Help Guide
                </Button>
              </div>
            </div>
          )}
          <ErrorBoundary key={tab} fallbackTitle={`Error in ${activeNav?.label ?? "view"}`}>
          {tab === "chat" && (
            <ChatView
              apiKey={apiKey}
              profiles={profiles}
              freeModels={freeModels}
              masterBrain={masterBrain}
              worktrees={worktrees}
              selectedModel={selectedChatModel}
              onSelectedModelChange={setSelectedChatModel}
              sessionId={activeChatId}
              chatBuffers={parallel.chatBuffers}
              streamingSessions={parallel.streamingSessions}
              onStartStream={parallel.startParallelChatStream}
              onAbortStream={parallel.abortChatStream}
              onRefreshFree={refreshFreeModels}
              onAfterTurn={() => refreshAll()}
              onRunTrackedJob={parallel.runTrackedJob}
            />
          )}
          {tab !== "chat" && (
            <div className="mx-auto w-full max-w-7xl space-y-5">
              <Suspense
                fallback={
                  <div className="flex items-center gap-2 py-12 text-xs text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Loading view...
                  </div>
                }
              >
                {tab === "home" && (
                  <OverviewView
                    health={health}
                    currency={currency}
                    modelCount={masterBrain?.total_models ?? 0}
                    onNavigate={(nextTab) => setTab(nextTab)}
                  />
                )}
                {tab === "spend" && (
                  <FinOpsView
                    apiKey={apiKey}
                    spend={spend}
                    daily={daily}
                    onRefresh={() => refreshAll()}
                  />
                )}
                {tab === "brain" && (
                  <CatalogBrainView
                    apiKey={apiKey}
                    onUpdated={(mb) => setMasterBrain(mb)}
                    onUseInChat={(id) => {
                      setSelectedChatModel(id);
                      setTab("chat");
                    }}
                  />
                )}
                {tab === "profiles" && (
                  <ProfilesView
                    apiKey={apiKey}
                    profiles={profiles}
                    events={events}
                    rankings={rankings}
                    onRefresh={() => refreshAll()}
                  />
                )}
                {tab === "ide" && <GuardIdeView apiKey={apiKey} events={events} mode="setup" />}
                {tab === "logs" && <GuardIdeView apiKey={apiKey} events={events} mode="logs" />}
              </Suspense>
            </div>
          )}
          </ErrorBoundary>
        </main>
      </div>

      <HelpDialog open={helpOpen} onOpenChange={setHelpOpen} activeTab={tab} />

      <Dialog open={notifOpen} onOpenChange={setNotifOpen}>
        <DialogContent aria-label="Parallel tasks and notifications" className="max-w-lg p-4 space-y-3">
          <div className="flex items-center justify-between border-b border-border pb-2">
            <div>
              <h2 className="text-sm font-semibold">Parallel Tasks &amp; Notifications</h2>
              <p className="text-[11px] text-muted-foreground">
                Live background chats, checks, and completion alerts.
              </p>
            </div>
            <div className="flex gap-1.5">
              <Button variant="ghost" size="sm" onClick={parallel.markAllRead}>
                Mark read
              </Button>
              <Button variant="ghost" size="sm" onClick={parallel.clearNotifications}>
                Clear
              </Button>
            </div>
          </div>

          {parallel.runningJobs.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[11px] font-semibold text-muted-foreground">Running Now</div>
              {parallel.runningJobs.map((j) => (
                <div
                  key={j.id}
                  className="flex items-center justify-between rounded-md border border-border bg-muted/40 px-2.5 py-2 text-xs"
                >
                  <span className="inline-flex items-center gap-2 font-mono">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-500" />
                    {j.label}
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      if (j.sessionId) setActiveChatId(j.sessionId);
                      setTab(j.targetTab);
                      setNotifOpen(false);
                    }}
                  >
                    View
                  </Button>
                </div>
              ))}
            </div>
          )}

          <div className="max-h-72 space-y-1.5 overflow-y-auto">
            {parallel.notifications.length === 0 ? (
              <p className="py-6 text-center text-xs text-muted-foreground">
                No notifications yet. Parallel chats and checks will notify you here on completion.
              </p>
            ) : (
              parallel.notifications.map((n) => (
                <div
                  key={n.id}
                  className="flex items-start justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-xs"
                >
                  <div className="flex items-start gap-2">
                    {n.status === "success" ? (
                      <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />
                    ) : (
                      <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                    )}
                    <div>
                      <div className="font-medium">{n.title}</div>
                      <div className="font-mono text-[11px] text-muted-foreground">{n.detail}</div>
                      <div className="text-[10px] text-muted-foreground">{n.timestamp}</div>
                    </div>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      if (n.sessionId) setActiveChatId(n.sessionId);
                      setTab(n.targetTab);
                      setNotifOpen(false);
                    }}
                  >
                    Open
                  </Button>
                </div>
              ))
            )}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={cmdOpen} onOpenChange={setCmdOpen}>
        <DialogContent aria-label="Command palette">
          <Command className="w-full">
            <Command.Input
              autoFocus
              placeholder="Jump to view or action..."
              className="w-full border-b border-border bg-transparent px-4 py-3 text-sm outline-none"
            />
            <Command.List className="max-h-64 overflow-y-auto p-2">
              <Command.Empty className="py-6 text-center text-xs text-muted-foreground">
                No matching commands.
              </Command.Empty>
              {NAV_ITEMS.map((item) => (
                <Command.Item
                  key={item.id}
                  value={item.label}
                  onSelect={() => {
                    setTab(item.id);
                    setExpandedMenu(
                      item.id === "spend" || item.id === "brain" || item.id === "profiles"
                        ? item.id
                        : null,
                    );
                    setCmdOpen(false);
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
                >
                  <item.icon className="h-4 w-4" />
                  {item.label}
                </Command.Item>
              ))}
              {SPEND_SUB_ITEMS.map((sub) => (
                <Command.Item
                  key={sub.id}
                  value={`Usage Budget ${sub.label}`}
                  onSelect={() => {
                    setSpendSubTab(sub.id);
                    setExpandedMenu("spend");
                    setCmdOpen(false);
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
                >
                  <sub.icon className="h-4 w-4" />
                  Usage &amp; Budget: {sub.label}
                </Command.Item>
              ))}
              {BRAIN_SUB_ITEMS.map((sub) => (
                <Command.Item
                  key={sub.id}
                  value={`Models ${sub.label}`}
                  onSelect={() => {
                    setBrainSubTab(sub.id);
                    setExpandedMenu("brain");
                    setCmdOpen(false);
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
                >
                  <sub.icon className="h-4 w-4" />
                  Models: {sub.label}
                </Command.Item>
              ))}
              {PROFILES_SUB_ITEMS.map((sub) => (
                <Command.Item
                  key={sub.id}
                  value={`Smart Routes ${sub.label}`}
                  onSelect={() => {
                    setProfilesSubTab(sub.id);
                    setExpandedMenu("profiles");
                    setCmdOpen(false);
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
                >
                  <sub.icon className="h-4 w-4" />
                  Smart Routes: {sub.label}
                </Command.Item>
              ))}
              <Command.Item
                value="Open Settings"
                onSelect={() => {
                  setCmdOpen(false);
                  setSettingsOpen(true);
                }}
                className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
              >
                <Settings className="h-4 w-4" />
                Open Settings & Defaults
              </Command.Item>
              <Command.Item
                value="Toggle Theme"
                onSelect={() => {
                  setDark((d) => !d);
                  setCmdOpen(false);
                }}
                className="flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-xs hover:bg-accent aria-selected:bg-accent"
              >
                {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
                Toggle Light / Dark Theme
              </Command.Item>
            </Command.List>
          </Command>
        </DialogContent>
      </Dialog>

      <SettingsDialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        dark={dark}
        onDarkChange={setDark}
        themePreset={themePreset}
        onThemePresetChange={setThemePreset}
      />
    </div>
    </TooltipProvider>
  );
}
