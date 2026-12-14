import { useState } from "react";
import { ArrowRight, LayoutGrid, List, Loader2, Pencil, RefreshCw, Search, ShieldCheck, Sparkles, Zap } from "lucide-react";
import { toast } from "sonner";
import { useGateway } from "@/lib/useGateway";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/components/ui/page-header";
import { PaginationBar } from "@/components/ui/pagination-bar";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { InfoTip, Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { apiFetch, type EventsResponse, type ProfileEntry } from "@/lib/api";

const PROFILE_USAGE_HINT: Record<string, string> = {
  "router/auto": "Default smart router (routes utility → fast, code → coding)",
  "router/coding": "Roo Code Code mode · Claude Code · multi-file edits",
  "router/plan": "Roo Code Architect mode · system planning",
  "router/reasoning": "Deep debugging & Loop Guard escalation",
  "router/fast": "Short Q&A, summaries & commit messages ($0)",
  "router/autocomplete": "Continue inline tab-autocomplete (FIM)",
  "router/free": "Free-tier chat & testing ($0)",
};

interface BanditItem {
  model: string;
  ucb_score: number;
  mean_reward: number;
  pulls: number;
}

interface ProfilesViewProps {
  apiKey: string;
  profiles: Record<string, ProfileEntry>;
  events: EventsResponse | null;
  rankings: Record<string, BanditItem[]>;
  onRefresh: () => Promise<void>;
}

export function ProfilesView({
  apiKey,
  profiles,
  events,
  rankings,
  onRefresh,
}: ProfilesViewProps) {
  const { profilesSubTab } = useGateway();
  const [smokeModel, setSmokeModel] = useState("");
  const [smokePage, setSmokePage] = useState(0);
  const [busy, setBusy] = useState(false);
  const [editRole, setEditRole] = useState<string | null>(null);
  const [editModel, setEditModel] = useState("");
  const [editFallbacks, setEditFallbacks] = useState("");
  const [editMaxTokens, setEditMaxTokens] = useState("4096");
  const [editCaching, setEditCaching] = useState(false);
  const [savingProfile, setSavingProfile] = useState(false);
  const [routeSearch, setRouteSearch] = useState("");
  const [routeViewMode, setRouteViewMode] = useState<"grid" | "table">("grid");
  const smokeRuns = events?.smoke_runs ?? [];
  const pagedSmoke = smokeRuns.slice(smokePage * 10, (smokePage + 1) * 10);
  const profileEntries = Object.entries(profiles);
  const filteredProfiles = profileEntries.filter(([name, cfg]) => {
    const q = routeSearch.trim().toLowerCase();
    if (!q) return true;
    return (
      name.toLowerCase().includes(q) ||
      cfg.model.toLowerCase().includes(q) ||
      (cfg.fallbacks || []).some((f) => f.toLowerCase().includes(q)) ||
      (PROFILE_USAGE_HINT[name] || "").toLowerCase().includes(q)
    );
  });
  const cachedCount = profileEntries.filter(([, cfg]) => cfg.prompt_caching).length;
  const fallbackCount = profileEntries.filter(
    ([name, cfg]) => (cfg.fallbacks || []).length > 0 || name === "router/free",
  ).length;

  function openEditProfile(role: string, cfg: ProfileEntry) {
    setEditRole(role);
    setEditModel(cfg.model);
    setEditFallbacks((cfg.fallbacks || []).join(", "));
    setEditMaxTokens(String(cfg.max_tokens || 4096));
    setEditCaching(Boolean(cfg.prompt_caching));
  }

  async function saveProfileEdit() {
    if (!editRole) return;
    const maxTok = Number.parseInt(editMaxTokens, 10);
    if (!editModel.trim() || !Number.isFinite(maxTok) || maxTok < 64 || maxTok > 32768) {
      toast.error("Enter a valid model slug and max_tokens (64–32768).");
      return;
    }
    setSavingProfile(true);
    try {
      await apiFetch(`/api/profiles/${editRole}`, apiKey, {
        method: "PUT",
        body: JSON.stringify({
          model: editModel.trim(),
          fallbacks: editFallbacks,
          max_tokens: maxTok,
          prompt_caching: editCaching,
        }),
      });
      toast.success(`Updated ${editRole} live`);
      setEditRole(null);
      await onRefresh();
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setSavingProfile(false);
    }
  }

  async function promoteToProfile(role: string, modelId: string) {
    setBusy(true);
    try {
      await apiFetch(`/api/profiles/${role}`, apiKey, {
        method: "PUT",
        body: JSON.stringify({ model: modelId }),
      });
      toast.success(`Set ${modelId} as primary for ${role}`);
      await onRefresh();
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function autoPickProfiles() {
    setBusy(true);
    try {
      const res = await apiFetch<{ updated: string[] }>("/api/profiles/auto-pick", apiKey, {
        method: "POST",
      });
      if (res.updated.length === 0) {
        toast.info("Sync Model Brain catalog first to auto-pick top models.");
      } else {
        toast.success(`Auto-updated ${res.updated.join(", ")} from Model Brain`);
        await onRefresh();
      }
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function runSmokeTest() {
    const model = smokeModel.trim();
    if (!model) {
      toast.warning("Enter an OpenRouter model ID first.");
      return;
    }
    setBusy(true);
    try {
      const res = await apiFetch<{ passed: boolean }>("/api/actions/smoke-test", apiKey, {
        method: "POST",
        body: JSON.stringify({ model }),
      });
      if (res.passed) {
        toast.success(`Smoke test PASSED for ${model}`);
      } else {
        toast.error(`Smoke test FAILED for ${model}`);
      }
      await onRefresh();
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function syncCatalog() {
    setBusy(true);
    try {
      const res = await apiFetch<{ model_count?: number }>("/api/actions/sync-models", apiKey, {
        method: "POST",
      });
      toast.success(`Catalog synced (${res.model_count ?? 0} models checked)`);
      await onRefresh();
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title={profilesSubTab === "testing" ? "Model Testing" : "Route Rules"}
        badge={profilesSubTab === "testing" ? "VERIFICATION & RANKINGS" : "SMART ROUTES"}
        description={
          profilesSubTab === "testing"
            ? "Run 4-case verification tests before promoting a model, and inspect live outcome win-rates."
            : "Smart aliases (router/*) with auto-fallbacks, prompt caching, and token caps — editable live."
        }
        actions={
          profilesSubTab === "routes" ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button size="sm" variant="outline" disabled={!apiKey || busy} onClick={() => void autoPickProfiles()}>
                  <Sparkles className="h-3.5 w-3.5 text-emerald-500" />
                  Auto-Pick Best
                </Button>
              </TooltipTrigger>
              <TooltipContent>Update router/coding, router/plan, and router/fast from Models Top Picks</TooltipContent>
            </Tooltip>
          ) : undefined
        }
      />
      {profilesSubTab === "routes" && (
        <div className="space-y-4">
          {/* Summary KPI Strip */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="rounded-xl border border-border/70 bg-card/75 px-4 py-3">
              <div className="text-[11px] uppercase tracking-wider text-muted-foreground">
                Active Route Aliases
              </div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums">
                {profileEntries.length}
              </div>
            </div>
            <div className="rounded-xl border border-border/70 bg-card/75 px-4 py-3">
              <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                <ShieldCheck className="h-3.5 w-3.5 text-primary" /> Fallback Protected
              </div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums">
                {fallbackCount} / {profileEntries.length}
              </div>
            </div>
            <div className="rounded-xl border border-border/70 bg-card/75 px-4 py-3">
              <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                <Zap className="h-3.5 w-3.5 text-primary" /> Prompt Caching
              </div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums">
                {cachedCount} / {profileEntries.length}
              </div>
            </div>
          </div>

          {/* Filter & View Switcher Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-border/70 bg-card/60 px-3.5 py-2.5">
            <div className="relative w-full sm:w-72">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={routeSearch}
                onChange={(e) => setRouteSearch(e.target.value)}
                placeholder="Search route alias or model..."
                className="h-8 pl-8 text-xs"
              />
            </div>
            <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5">
              <button
                type="button"
                onClick={() => setRouteViewMode("grid")}
                aria-label="Route card view"
                title="Card Grid View"
                className={`rounded-md p-1.5 transition ${
                  routeViewMode === "grid"
                    ? "bg-card text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <LayoutGrid className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setRouteViewMode("table")}
                aria-label="Route table view"
                title="Table View"
                className={`rounded-md p-1.5 transition ${
                  routeViewMode === "table"
                    ? "bg-card text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <List className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          {routeViewMode === "grid" ? (
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
              {filteredProfiles.map(([name, cfg]) => {
                const fbs = cfg.fallbacks || [];
                return (
                  <div
                    key={name}
                    className="flex flex-col justify-between rounded-xl border border-border/80 bg-card/85 p-4 transition hover:border-primary/50 hover:bg-card"
                  >
                    <div className="space-y-3">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant="secondary" className="font-mono text-xs">
                              {name}
                            </Badge>
                            {cfg.prompt_caching && (
                              <Badge variant="success" className="font-mono text-[10px]">
                                Prompt Cache
                              </Badge>
                            )}
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {PROFILE_USAGE_HINT[name] || cfg.description || "Custom routing alias"}
                          </p>
                        </div>
                        <Button
                          variant="outline"
                          size="sm"
                          aria-label={`Edit ${name}`}
                          onClick={() => openEditProfile(name, cfg)}
                        >
                          <Pencil className="h-3.5 w-3.5" />
                          Edit
                        </Button>
                      </div>

                      <div className="space-y-2 rounded-lg border border-border/60 bg-muted/30 p-3">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                          <span className="font-mono uppercase tracking-wider text-muted-foreground">
                            Primary
                          </span>
                          <span className="truncate rounded-md border border-primary/35 bg-primary/10 px-2 py-0.5 font-mono text-xs font-medium text-foreground">
                            {cfg.model}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                          <span className="inline-flex items-center gap-1 font-mono uppercase tracking-wider text-muted-foreground">
                            <ArrowRight className="h-3 w-3 text-primary" /> Fallbacks
                          </span>
                          {fbs.length > 0 ? (
                            fbs.map((fb) => (
                              <span
                                key={fb}
                                className="rounded border border-border/80 bg-background/70 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
                              >
                                {fb}
                              </span>
                            ))
                          ) : name === "router/free" ? (
                            <span className="font-mono text-[11px] text-primary">
                              Auto-populated from Master Brain :free pool
                            </span>
                          ) : (
                            <span className="font-mono text-[11px] text-muted-foreground">
                              None configured
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="mt-3 flex items-center justify-between border-t border-border/60 pt-2.5 font-mono text-[11px] text-muted-foreground">
                      <span>Max Tokens: {cfg.max_tokens.toLocaleString()}</span>
                      <span>Alias: {name}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>Active Route Rules ({filteredProfiles.length})</CardTitle>
                <CardDescription>
                  Point VS Code, Claude Code, or Hermes to a profile instead of hardcoding one model — switch models live anytime.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Profile &amp; Where Used</TableHead>
                      <TableHead>Primary Model</TableHead>
                      <TableHead>Fallbacks</TableHead>
                      <TableHead>Max Tokens</TableHead>
                      <TableHead className="text-right">Edit</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {filteredProfiles.map(([name, cfg]) => (
                      <TableRow key={name}>
                        <TableCell>
                          <Badge variant="secondary" className="font-mono">
                            {name}
                          </Badge>
                          <div className="mt-1 text-[11px] text-muted-foreground">
                            {PROFILE_USAGE_HINT[name] || cfg.description || "Custom routing alias"}
                          </div>
                        </TableCell>
                        <TableCell className="font-mono text-xs">{cfg.model}</TableCell>
                        <TableCell className="font-mono text-xs text-muted-foreground">
                          {(cfg.fallbacks || []).join(", ") || "—"}
                        </TableCell>
                        <TableCell className="font-mono text-xs">{cfg.max_tokens}</TableCell>
                        <TableCell className="text-right">
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`Edit ${name}`}
                            onClick={() => openEditProfile(name, cfg)}
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {profilesSubTab === "testing" && (
        <>
          <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1.5">
            <CardTitle>Model Verification Gate (4-Case Test)</CardTitle>
            <CardDescription>
              Verify tool_call, diff_edit, json_mode, and reasoning before promoting any model to a profile.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <InfoTip
              label="Candidate slug help"
              text="Paste any OpenRouter model slug (e.g. anthropic/claude-sonnet-4) from Model Brain or openrouter.ai/models."
            />
            <Input
              value={smokeModel}
              onChange={(e) => setSmokeModel(e.target.value)}
              placeholder="e.g. anthropic/claude-sonnet-4"
              aria-label="Candidate model slug"
              className="h-8 w-64 font-mono text-xs"
            />
            <Button size="sm" disabled={busy} onClick={runSmokeTest}>
              {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {busy ? "Testing..." : "Smoke Test"}
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Model</TableHead>
                <TableHead>Tool Call</TableHead>
                <TableHead>Diff Edit</TableHead>
                <TableHead>JSON Mode</TableHead>
                <TableHead>Reasoning</TableHead>
                <TableHead>Result</TableHead>
                <TableHead className="text-right">Promote</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {pagedSmoke.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-6 text-center text-xs text-muted-foreground">
                    No verification tests run yet. Enter a candidate model above and click Smoke Test.
                  </TableCell>
                </TableRow>
              ) : (
                pagedSmoke.map((r, i) => (
                  <TableRow key={`${r.model}-${i}`}>
                    <TableCell className="font-mono">{r.model}</TableCell>
                    <TableCell>{r.tool_call_ok ? "PASS" : "FAIL"}</TableCell>
                    <TableCell>{r.diff_edit_ok ? "PASS" : "FAIL"}</TableCell>
                    <TableCell>{r.json_mode_ok ? "PASS" : "FAIL"}</TableCell>
                    <TableCell>{r.reasoning_ok ? "PASS" : "FAIL"}</TableCell>
                    <TableCell>
                      <Badge variant={r.passed ? "success" : "destructive"}>
                        {r.passed ? "PASS" : "FAIL"}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right">
                      {r.passed ? (
                        <Select onValueChange={(role) => void promoteToProfile(role, r.model)}>
                          <SelectTrigger className="h-7 w-32 text-[11px] font-mono ml-auto">
                            <SelectValue placeholder="Promote..." />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="router/coding">router/coding</SelectItem>
                            <SelectItem value="router/plan">router/plan</SelectItem>
                            <SelectItem value="router/fast">router/fast</SelectItem>
                            <SelectItem value="router/autocomplete">router/autocomplete</SelectItem>
                          </SelectContent>
                        </Select>
                      ) : (
                        <span className="text-[11px] text-muted-foreground">—</span>
                      )}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
          {smokeRuns.length > 10 && (
            <PaginationBar
              page={smokePage}
              pageSize={10}
              total={smokeRuns.length}
              onPageChange={setSmokePage}
            />
          )}
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-1.5">
              Live Outcome Win-Rate
              <InfoTip
                label="Live outcome win-rate explanation"
                text="Balances observed success rate, latency, and cost per profile using local SQLite telemetry (UCB1)."
              />
            </CardTitle>
            <CardDescription>
              Higher score means stronger observed reliability and cost-efficiency for that profile.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Role</TableHead>
                  <TableHead>Model</TableHead>
                  <TableHead>UCB</TableHead>
                  <TableHead>Reward</TableHead>
                  <TableHead>Pulls</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {Object.keys(rankings).length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={5} className="py-6 text-center text-xs text-muted-foreground">
                      No telemetry rankings yet — scores populate automatically as requests complete.
                    </TableCell>
                  </TableRow>
                ) : (
                  Object.entries(rankings).flatMap(([role, items]) =>
                    items.map((it) => (
                      <TableRow key={`${role}-${it.model}`}>
                        <TableCell className="font-mono">{role}</TableCell>
                        <TableCell className="font-mono">{it.model}</TableCell>
                        <TableCell className="font-mono">{it.ucb_score.toFixed(4)}</TableCell>
                        <TableCell className="font-mono">{it.mean_reward.toFixed(4)}</TableCell>
                        <TableCell>{it.pulls}</TableCell>
                      </TableRow>
                    )),
                  )
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>Recent Catalog Snapshots</CardTitle>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  disabled={busy}
                  aria-label="Sync OpenRouter catalog"
                  className="h-8 w-8"
                  onClick={syncCatalog}
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Check OpenRouter for new models &amp; price changes</TooltipContent>
            </Tooltip>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Timestamp</TableHead>
                  <TableHead>Models</TableHead>
                  <TableHead>Diff Summary</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(events?.catalog_snapshots ?? []).map((s, idx) => (
                  <TableRow key={`${s.timestamp}-${idx}`}>
                    <TableCell className="font-mono">{s.timestamp}</TableCell>
                    <TableCell>{s.model_count}</TableCell>
                    <TableCell>{s.diff_summary}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
        </>
      )}

      <Dialog open={Boolean(editRole)} onOpenChange={(o) => !o && setEditRole(null)}>
        <DialogContent aria-label="Edit routing profile" className="max-w-md p-5 space-y-4">
          <div className="space-y-1 border-b border-border pb-3">
            <h3 className="text-sm font-semibold font-mono">Edit {editRole}</h3>
            <p className="text-xs text-muted-foreground">
              Saves to config/profiles.yaml and applies live with zero restart.
            </p>
          </div>
          <div className="space-y-3 text-xs">
            <div className="space-y-1">
              <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                Primary Model Slug
              </span>
              <Input
                value={editModel}
                onChange={(e) => setEditModel(e.target.value)}
                className="font-mono text-xs"
              />
            </div>
            <div className="space-y-1">
              <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                Fallback Models (comma-separated)
              </span>
              <Input
                value={editFallbacks}
                onChange={(e) => setEditFallbacks(e.target.value)}
                placeholder="google/gemini-2.5-pro, deepseek/deepseek-chat"
                className="font-mono text-xs"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                  Max Tokens
                </span>
                <Input
                  type="number"
                  min="64"
                  max="32768"
                  value={editMaxTokens}
                  onChange={(e) => setEditMaxTokens(e.target.value)}
                  className="font-mono text-xs"
                />
              </div>
              <div className="space-y-1">
                <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                  Prompt Caching
                </span>
                <Button
                  type="button"
                  variant={editCaching ? "default" : "outline"}
                  size="sm"
                  className="w-full"
                  onClick={() => setEditCaching((v) => !v)}
                >
                  {editCaching ? "Enabled" : "Disabled"}
                </Button>
              </div>
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="outline" size="sm" onClick={() => setEditRole(null)}>
              Cancel
            </Button>
            <Button size="sm" disabled={savingProfile} onClick={() => void saveProfileEdit()}>
              {savingProfile ? "Saving..." : "Save Profile"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
