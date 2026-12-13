import { useMemo, useState } from "react";
import {
  Code2,
  Copy,
  Eye,
  Image as ImageIcon,
  LayoutGrid,
  List,
  MessageSquare,
  RefreshCw,
  Scale,
  Search,
  Sparkles,
  Video,
  Volume2,
  X,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { ModelCompareDialog, ModelCompareMatrix } from "@/components/ModelCompareDialog";
import { TopModelInspector } from "@/components/TopModelInspector";
import { ModelDetailPage } from "@/components/views/ModelDetailPage";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DottedMeter } from "@/components/ui/dotted-meter";
import { EmptyState } from "@/components/ui/empty-state";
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
import {
  apiFetch,
  formatPrice1M,
  type CurrencyCode,
  type MasterBrainModel,
  type MasterBrainResponse,
} from "@/lib/api";
import { useGateway } from "@/lib/useGateway";

interface CatalogBrainViewProps {
  apiKey: string;
  onUpdated?: (data: MasterBrainResponse) => void;
  onUseInChat?: (modelId: string) => void;
}

const CATEGORY_LABELS: Record<string, string> = {
  code: "Code & Engineering",
  chat: "General Chat & Writing",
  image: "Image Generation & Vision",
  audio: "Audio & Speech",
  video: "Video Generation / Editing",
  free: "Best Free Models ($0)",
};

const CATEGORY_META: Record<string, { icon: typeof Code2; color: string }> = {
  code: { icon: Code2, color: "text-emerald-500" },
  chat: { icon: MessageSquare, color: "text-sky-500" },
  image: { icon: ImageIcon, color: "text-violet-500" },
  audio: { icon: Volume2, color: "text-amber-500" },
  video: { icon: Video, color: "text-rose-500" },
  free: { icon: Zap, color: "text-emerald-400" },
};

export function CatalogBrainView({ apiKey, onUpdated, onUseInChat }: CatalogBrainViewProps) {
  const {
    currency,
    setCurrency,
    masterBrain: data,
    setMasterBrain,
    brainSubTab,
    setBrainSubTab,
    selectedModelSlug,
    openModelDetail,
  } = useGateway();
  const [category, setCategory] = useState("code");
  const [search, setSearch] = useState("");
  const [catalogViewMode, setCatalogViewMode] = useState<"grid" | "table">("grid");
  const [catalogQuickFilter, setCatalogQuickFilter] = useState<"all" | "free" | "long">("all");
  const [catalogSort, setCatalogSort] = useState<"score" | "cost" | "context">("score");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(24);
  const [busy, setBusy] = useState(false);
  const [focusedChartModelId, setFocusedChartModelId] = useState<string | null>(null);
  const [hoveredChartModelId, setHoveredChartModelId] = useState<string | null>(null);
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [compareOpen, setCompareOpen] = useState(false);

  const modelById = useMemo(() => {
    const map = new Map<string, MasterBrainModel>();
    if (!data?.categories) return map;
    for (const block of Object.values(data.categories)) {
      for (const m of block.catalog) {
        if (!map.has(m.id)) map.set(m.id, m);
      }
    }
    return map;
  }, [data]);

  const allCatalogList = useMemo(() => Array.from(modelById.values()), [modelById]);

  const compareModels = useMemo(
    () => compareIds.map((id) => modelById.get(id)).filter((m): m is MasterBrainModel => Boolean(m)),
    [compareIds, modelById],
  );

  function applyPreset(catKey: string) {
    const picks = data?.categories?.[catKey]?.top?.slice(0, 3).map((m) => m.id) ?? [];
    if (picks.length === 0) {
      toast.info("Sync Catalog first to load category models.");
      return;
    }
    setCompareIds(picks);
  }

  function toggleCompare(modelId: string) {
    setCompareIds((prev) => {
      if (prev.includes(modelId)) return prev.filter((id) => id !== modelId);
      if (prev.length >= 4) {
        toast.info("You can compare up to 4 models at once.");
        return prev;
      }
      return [...prev, modelId];
    });
  }

  function renderModelActions(m: MasterBrainModel) {
    const inCompare = compareIds.includes(m.id);
    return (
      <div className="inline-flex items-center gap-1">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              aria-label={`Inspect ${m.id}`}
              onClick={() => openModelDetail(m.id)}
            >
              <Eye className="h-3.5 w-3.5" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Inspect model details &amp; score breakdown</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant={inCompare ? "secondary" : "ghost"}
              size="sm"
              aria-label={inCompare ? `Remove ${m.id} from compare` : `Add ${m.id} to compare`}
              onClick={() => toggleCompare(m.id)}
            >
              <Scale className={`h-3.5 w-3.5 ${inCompare ? "text-emerald-500" : ""}`} />
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            {inCompare ? "Remove from comparison" : "Add to side-by-side comparison (max 4)"}
          </TooltipContent>
        </Tooltip>
        {onUseInChat && (
          <Button variant="outline" size="sm" onClick={() => onUseInChat(m.id)}>
            Use in Chat
          </Button>
        )}
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              aria-label={`Copy ${m.id}`}
              onClick={() => {
                navigator.clipboard.writeText(m.id);
                toast.success(`Copied ${m.id}`);
              }}
            >
              <Copy className="h-3.5 w-3.5" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Copy model slug</TooltipContent>
        </Tooltip>
      </div>
    );
  }

  async function refreshLive() {
    setBusy(true);
    try {
      const res = await apiFetch<MasterBrainResponse>("/api/master-brain/refresh", apiKey, {
        method: "POST",
      });
      setMasterBrain(res);
      if (onUpdated) onUpdated(res);
      toast.success(`Master Brain scored ${res.total_models} live OpenRouter models`);
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const catBlock = data?.categories?.[category] ?? { available_count: 0, top: [], catalog: [] };
  const query = search.trim().toLowerCase();
  const filteredCatalog = useMemo(() => {
    const base = catBlock.catalog.filter((m) => {
      if (query && !m.id.toLowerCase().includes(query) && !m.name.toLowerCase().includes(query)) {
        return false;
      }
      if (catalogQuickFilter === "free" && m.prompt_usd_1m > 0) return false;
      if (catalogQuickFilter === "long" && m.context_length < 128_000) return false;
      return true;
    });
    if (catalogSort === "cost") {
      return [...base].sort((a, b) => a.prompt_usd_1m - b.prompt_usd_1m || b.master_score - a.master_score);
    }
    if (catalogSort === "context") {
      return [...base].sort((a, b) => b.context_length - a.context_length || b.master_score - a.master_score);
    }
    return base;
  }, [catBlock.catalog, query, catalogQuickFilter, catalogSort]);
  const pagedCatalog = filteredCatalog.slice(page * pageSize, (page + 1) * pageSize);

  const usdInrRate = data?.usd_inr_rate ?? 84.5;

  function fmtPrice(usd: number, inr: number): string {
    return formatPrice1M(usd, inr, currency, usdInrRate);
  }

  if (brainSubTab === "model") {
    const selectedModel = selectedModelSlug ? (modelById.get(selectedModelSlug) ?? null) : null;
    return (
      <div className="space-y-5">
        <ModelDetailPage
          model={selectedModel}
          slug={selectedModelSlug}
          inCompare={selectedModel ? compareIds.includes(selectedModel.id) : false}
          onToggleCompare={toggleCompare}
          onBack={() => setBrainSubTab("top")}
          onUseInChat={onUseInChat}
          onSyncCatalog={() => void refreshLive()}
        />
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title={
          brainSubTab === "catalog"
            ? "All Models"
            : brainSubTab === "compare"
              ? "Compare Models"
              : "Top Picks"
        }
        badge={
          brainSubTab === "catalog"
            ? "LIVE CATALOG"
            : brainSubTab === "compare"
              ? "SIDE-BY-SIDE"
              : "TOP-5 RANKER"
        }
        description={
          brainSubTab === "catalog"
            ? "Browse, search, and compare every live OpenRouter model by category and USD/INR pricing."
            : brainSubTab === "compare"
              ? "Compare up to 4 models side-by-side across score, context, pricing, capabilities, and local telemetry."
              : "Weighted Top-5 picks per category (Paper Prior 35% · Local Outcomes 35% · Capabilities 15% · Cost 15%)."
        }
        actions={
          <Tooltip>
            <TooltipTrigger asChild>
              <Button size="sm" disabled={!apiKey || busy} onClick={refreshLive}>
                <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
                {busy ? "Syncing..." : "Sync Catalog"}
              </Button>
            </TooltipTrigger>
            <TooltipContent>Fetch live OpenRouter models &amp; recalculate Top-5 picks</TooltipContent>
          </Tooltip>
        }
      />
      {brainSubTab !== "compare" && (
        <div className="space-y-4">
          <div className="flex flex-col gap-3 border-b border-border/60 pb-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="font-mono font-medium text-foreground">
                {data?.total_models ?? 0} live
              </span>
              <span>·</span>
              <span className="font-mono">{catBlock.available_count} in {category}</span>
              <span>·</span>
              <span className="font-mono">
                {data?.refreshed_at ? `Synced ${data.refreshed_at.slice(0, 10)}` : "Not synced"}
              </span>
              <a
                href="https://openrouter.ai/models"
                target="_blank"
                rel="noreferrer"
                className="text-emerald-600 hover:underline dark:text-emerald-400"
              >
                openrouter.ai/models ↗
              </a>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Select value={currency} onValueChange={(v) => setCurrency(v as CurrencyCode)}>
                <SelectTrigger className="h-8 w-24 text-xs" aria-label="Currency">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="USD">$ USD</SelectItem>
                  <SelectItem value="INR">₹ INR</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          {brainSubTab === "top" && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-2.5 md:grid-cols-3 2xl:grid-cols-6">
                {Object.entries(CATEGORY_LABELS).map(([catKey, label]) => {
                  const block = data?.categories?.[catKey];
                  const leader = block?.top?.[0];
                  const isActive = category === catKey;
                  const meta = CATEGORY_META[catKey] ?? { icon: Sparkles, color: "text-primary" };
                  const CatIcon = meta.icon;
                  const lowestIn = block?.top?.length
                    ? block.top.reduce(
                        (best, cur) =>
                          cur.prompt_usd_1m < best.prompt_usd_1m ? cur : best,
                        block.top[0],
                      )
                    : null;
                  return (
                    <button
                      key={catKey}
                      type="button"
                      aria-pressed={isActive}
                      onClick={() => {
                        setCategory(catKey);
                        setFocusedChartModelId(null);
                        setPage(0);
                      }}
                      className={`flex flex-col justify-between rounded-xl border p-3 text-left transition-all ${
                        isActive
                          ? "border-primary/60 bg-primary/[0.08] shadow-sm"
                          : "border-border/70 bg-card/70 hover:border-foreground/25"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 text-xs font-semibold leading-snug text-foreground">
                          <CatIcon className={`h-3.5 w-3.5 shrink-0 ${meta.color}`} />
                          <span>{label}</span>
                        </span>
                        <Badge
                          variant={isActive ? "default" : "outline"}
                          className="shrink-0 font-mono text-[10px]"
                        >
                          {block?.available_count ?? 0}
                        </Badge>
                      </div>
                      <div className="mt-2.5 space-y-1">
                        <div className="truncate text-[11px] font-medium text-muted-foreground">
                          {leader ? `#1 ${leader.name}` : "No leader synced"}
                        </div>
                        <div className="flex items-center justify-between font-mono text-[11px] tabular-nums">
                          <span className="font-semibold text-emerald-600 dark:text-emerald-400">
                            {leader ? `${leader.master_score} pts` : "—"}
                          </span>
                          <span className="text-muted-foreground">
                            {lowestIn
                              ? lowestIn.is_free
                                ? currency === "INR"
                                  ? "₹0 Free"
                                  : "$0 Free"
                                : fmtPrice(lowestIn.prompt_usd_1m, lowestIn.prompt_inr_1m)
                              : "—"}
                          </span>
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>

              {catBlock.available_count === 0 ? (
                <EmptyState
                  icon={Sparkles}
                  title="No Top Picks loaded yet"
                  description={
                    data?.total_models === 0
                      ? "Sync the OpenRouter catalog to score and rank Top-5 models for each category."
                      : `No live models currently advertised on OpenRouter for "${CATEGORY_LABELS[category]}".`
                  }
                  action={
                    data?.total_models === 0 ? (
                      <Button size="sm" disabled={!apiKey || busy} onClick={refreshLive}>
                        <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
                        Sync Catalog
                      </Button>
                    ) : undefined
                  }
                />
              ) : (
                (() => {
                  const rawIdx = focusedChartModelId
                    ? catBlock.top.findIndex((m) => m.id === focusedChartModelId)
                    : 0;
                  const inspectedIdx = rawIdx >= 0 ? rawIdx : 0;
                  const inspectedModel = catBlock.top[inspectedIdx];
                  if (!inspectedModel) return null;

                  return (
                    <div className="space-y-3">
                      {/* Mobile-only horizontal rank pills */}
                      <div className="flex gap-1.5 overflow-x-auto pb-1 lg:hidden">
                        {catBlock.top.map((m, idx) => {
                          const isSelected = m.id === inspectedModel.id;
                          return (
                            <Button
                              key={m.id}
                              type="button"
                              size="sm"
                              variant={isSelected ? "default" : "outline"}
                              onClick={() => setFocusedChartModelId(m.id)}
                              className="shrink-0 gap-1.5 font-mono text-xs"
                            >
                              <span>#{idx + 1}</span>
                              <span className="max-w-28 truncate font-sans">{m.name}</span>
                            </Button>
                          );
                        })}
                      </div>

                      <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-12">
                        {/* Left (Desktop): Equal-Height Top-5 Leaderboard */}
                        <div className="hidden lg:col-span-5 lg:flex lg:flex-col lg:justify-between lg:gap-2.5">
                          {catBlock.top.map((m, idx) => {
                            const isSelected = m.id === inspectedModel.id;
                            const isHovered = m.id === hoveredChartModelId;
                            return (
                              <button
                                key={m.id}
                                type="button"
                                onMouseEnter={() => setHoveredChartModelId(m.id)}
                                onMouseLeave={() => setHoveredChartModelId(null)}
                                onClick={() => setFocusedChartModelId(m.id)}
                                className={`flex flex-1 w-full items-center justify-between gap-3 rounded-xl border px-3.5 py-3 text-left transition-all ${
                                  isSelected
                                    ? "border-primary bg-primary/[0.08] ring-1 ring-primary/35"
                                    : isHovered
                                      ? "border-primary/60 bg-primary/[0.04]"
                                      : "border-border/75 bg-card/70 hover:border-foreground/25 hover:bg-card"
                                }`}
                              >
                                <div className="min-w-0 space-y-1">
                                  <div className="flex items-center gap-2 font-mono text-[11px]">
                                    <span
                                      className={
                                        idx === 0 || isSelected
                                          ? "font-semibold text-primary"
                                          : "font-medium text-muted-foreground"
                                      }
                                    >
                                      #{idx + 1}
                                    </span>
                                    <span className="text-muted-foreground">·</span>
                                    <span className="text-muted-foreground">{m.level}</span>
                                    {m.is_free && (
                                      <Badge
                                        variant="secondary"
                                        className="px-1.5 py-0 font-mono text-[9px] text-emerald-500"
                                      >
                                        {currency === "INR" ? "₹0" : "$0"}
                                      </Badge>
                                    )}
                                  </div>
                                  <div className="truncate text-sm font-semibold text-foreground">
                                    {m.name}
                                  </div>
                                  <div className="truncate font-mono text-[11px] text-muted-foreground">
                                    {Math.round(m.context_length / 1000)}k ctx ·{" "}
                                    {fmtPrice(m.prompt_usd_1m, m.prompt_inr_1m)} in /{" "}
                                    {fmtPrice(m.completion_usd_1m, m.completion_inr_1m)} out
                                  </div>
                                </div>
                                <div className="shrink-0 text-right font-mono">
                                  <div className="text-base font-bold tabular-nums text-primary">
                                    {m.master_score}
                                  </div>
                                  <div className="text-[10px] text-muted-foreground">pts</div>
                                </div>
                              </button>
                            );
                          })}
                        </div>

                        {/* Right: Equal-Height Animated Model Details, Trading Chart & Compare Panel */}
                        <div className="lg:col-span-7">
                          <TopModelInspector
                            apiKey={apiKey}
                            model={inspectedModel}
                            rankIndex={inspectedIdx}
                            allTopModels={catBlock.top}
                            hoveredModelId={hoveredChartModelId}
                            onHoverModel={setHoveredChartModelId}
                            currency={currency}
                            usdInrRate={usdInrRate}
                            inCompare={compareIds.includes(inspectedModel.id)}
                            onSelectModel={setFocusedChartModelId}
                            onToggleCompare={toggleCompare}
                            onUseInChat={onUseInChat}
                            onOpenFullPage={openModelDetail}
                          />
                        </div>
                      </div>
                    </div>
                  );
                })()
              )}
            </div>
          )}
        </div>
      )}

      {brainSubTab === "catalog" && (
        <div className="space-y-4">
          {/* Category Bento Strip (matching Top Picks) */}
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
            {Object.entries(CATEGORY_LABELS).map(([catKey, label]) => {
              const block = data?.categories?.[catKey];
              const isActive = category === catKey;
              const meta = CATEGORY_META[catKey] ?? { icon: Sparkles, color: "text-primary" };
              const CatIcon = meta.icon;
              return (
                <button
                  key={catKey}
                  type="button"
                  onClick={() => {
                    setCategory(catKey);
                    setPage(0);
                  }}
                  className={`flex items-center justify-between gap-2 rounded-xl border px-3 py-2.5 text-left transition ${
                    isActive
                      ? "border-primary/70 bg-primary/10 shadow-[0_0_0_1px_color-mix(in_oklch,var(--primary)_35%,transparent)]"
                      : "border-border/70 bg-card/70 hover:border-border hover:bg-card"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <CatIcon className={`h-3.5 w-3.5 shrink-0 ${meta.color}`} />
                    <span className="truncate text-xs font-medium">{label}</span>
                  </div>
                  <span className="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
                    {block?.available_count ?? 0}
                  </span>
                </button>
              );
            })}
          </div>

          {/* Filter, Sort & View Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-border/70 bg-card/60 px-3.5 py-2.5">
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
              <div className="relative w-full sm:w-64">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={search}
                  onChange={(e) => {
                    setSearch(e.target.value);
                    setPage(0);
                  }}
                  placeholder={`Search ${filteredCatalog.length} models...`}
                  className="h-8 pl-8 text-xs"
                />
              </div>
              <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5 text-[11px]">
                {(
                  [
                    { id: "all", label: "All" },
                    { id: "free", label: "Free ($0)" },
                    { id: "long", label: "128k+ Ctx" },
                  ] as const
                ).map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => {
                      setCatalogQuickFilter(f.id);
                      setPage(0);
                    }}
                    className={`rounded-md px-2.5 py-1 font-medium transition ${
                      catalogQuickFilter === f.id
                        ? "bg-card text-foreground shadow-xs"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="flex items-center gap-2">
              <Select
                value={catalogSort}
                onValueChange={(v) => {
                  setCatalogSort(v as "score" | "cost" | "context");
                  setPage(0);
                }}
              >
                <SelectTrigger className="h-8 w-36 text-xs" aria-label="Sort models">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="score">Rank Score</SelectItem>
                  <SelectItem value="cost">Lowest Cost</SelectItem>
                  <SelectItem value="context">Largest Context</SelectItem>
                </SelectContent>
              </Select>

              <div className="inline-flex rounded-lg border border-border/70 bg-muted/40 p-0.5">
                <button
                  type="button"
                  onClick={() => setCatalogViewMode("grid")}
                  aria-label="Grid view"
                  title="Card Grid View"
                  className={`rounded-md p-1.5 transition ${
                    catalogViewMode === "grid"
                      ? "bg-card text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <LayoutGrid className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setCatalogViewMode("table")}
                  aria-label="Table view"
                  title="Table View"
                  className={`rounded-md p-1.5 transition ${
                    catalogViewMode === "table"
                      ? "bg-card text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <List className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </div>

          {filteredCatalog.length === 0 ? (
            <Card>
              <CardContent className="py-10 text-center text-xs text-muted-foreground">
                {data?.total_models === 0
                  ? "Click Sync Catalog above to fetch live OpenRouter models."
                  : "No models match your current category or filter criteria."}
              </CardContent>
            </Card>
          ) : catalogViewMode === "grid" ? (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                {pagedCatalog.map((m) => {
                  const isFree = m.prompt_usd_1m === 0 && m.completion_usd_1m === 0;
                  const inCompare = compareIds.includes(m.id);
                  return (
                    <div
                      key={m.id}
                      className="flex flex-col justify-between rounded-xl border border-border/80 bg-card/85 p-4 transition hover:border-primary/50 hover:bg-card"
                    >
                      <div className="space-y-2.5">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <button
                              type="button"
                              onClick={() => openModelDetail(m.id)}
                              className="truncate text-left text-sm font-semibold hover:text-primary hover:underline"
                            >
                              {m.name}
                            </button>
                            <div className="truncate font-mono text-[11px] text-muted-foreground">
                              {m.id}
                            </div>
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            {isFree && (
                              <Badge variant="success" className="font-mono text-[10px]">
                                Free
                              </Badge>
                            )}
                            <Badge variant="outline" className="font-mono text-[10px]">
                              {m.level}
                            </Badge>
                          </div>
                        </div>

                        <div className="space-y-1">
                          <div className="flex items-center justify-between text-[11px]">
                            <span className="text-muted-foreground">Master Score</span>
                            <span className="font-mono font-semibold text-primary tabular-nums">
                              {m.master_score} pts
                            </span>
                          </div>
                          <DottedMeter percent={Math.min(100, Math.max(5, m.master_score))} />
                        </div>

                        <div className="grid grid-cols-3 gap-2 rounded-lg bg-muted/40 px-2.5 py-2 font-mono text-[11px]">
                          <div>
                            <div className="text-[10px] text-muted-foreground">Context</div>
                            <div className="font-semibold tabular-nums">
                              {Math.round(m.context_length / 1000)}k
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-muted-foreground">In / 1M</div>
                            <div className="font-semibold tabular-nums">
                              {fmtPrice(m.prompt_usd_1m, m.prompt_inr_1m)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-muted-foreground">Out / 1M</div>
                            <div className="font-semibold tabular-nums">
                              {fmtPrice(m.completion_usd_1m, m.completion_inr_1m)}
                            </div>
                          </div>
                        </div>
                      </div>

                      <div className="mt-3 flex flex-wrap items-center justify-between gap-1.5 border-t border-border/60 pt-2.5">
                        <div className="flex items-center gap-1.5">
                          {onUseInChat && (
                            <Button variant="outline" size="sm" onClick={() => onUseInChat(m.id)}>
                              Use in Chat
                            </Button>
                          )}
                          <Button
                            variant={inCompare ? "secondary" : "ghost"}
                            size="sm"
                            onClick={() => toggleCompare(m.id)}
                          >
                            {inCompare ? "In Compare" : "+ Compare"}
                          </Button>
                        </div>
                        <div className="flex items-center gap-1">
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`Copy ${m.id}`}
                            onClick={() => {
                              navigator.clipboard.writeText(m.id);
                              toast.success(`Copied ${m.id}`);
                            }}
                          >
                            <Copy className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`Inspect ${m.id}`}
                            onClick={() => openModelDetail(m.id)}
                          >
                            <Eye className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              <PaginationBar
                page={page}
                pageSize={pageSize}
                total={filteredCatalog.length}
                onPageChange={setPage}
                onPageSizeChange={(sz) => {
                  setPageSize(sz);
                  setPage(0);
                }}
                pageSizeOptions={[24, 48, 96]}
              />
            </div>
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>All Models ({filteredCatalog.length})</CardTitle>
                <CardDescription>
                  Live models in {CATEGORY_LABELS[category]} sorted by {catalogSort}.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>
                        <span className="inline-flex items-center gap-1">
                          Model &amp; Slug
                          <InfoTip
                            label="Model slug info"
                            text="Copy any slug (provider/model) to paste into Chat Override Slug or Profiles Smoke Test."
                          />
                        </span>
                      </TableHead>
                      <TableHead>Level</TableHead>
                      <TableHead>Context</TableHead>
                      <TableHead>In / Out per 1M ({currency})</TableHead>
                      <TableHead>Score</TableHead>
                      <TableHead className="text-right">Actions</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {pagedCatalog.map((m) => (
                      <TableRow key={m.id}>
                        <TableCell className="text-xs">
                          <button
                            type="button"
                            onClick={() => openModelDetail(m.id)}
                            className="text-left font-medium hover:text-primary hover:underline"
                          >
                            {m.name}
                          </button>
                          <div className="font-mono text-[11px] text-muted-foreground">{m.id}</div>
                        </TableCell>
                        <TableCell>
                          <Badge variant="outline" className="font-mono">
                            {m.level}
                          </Badge>
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {Math.round(m.context_length / 1000)}k
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {fmtPrice(m.prompt_usd_1m, m.prompt_inr_1m)} /{" "}
                          {fmtPrice(m.completion_usd_1m, m.completion_inr_1m)}
                        </TableCell>
                        <TableCell className="font-mono text-xs">{m.master_score}</TableCell>
                        <TableCell className="text-right">{renderModelActions(m)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                <PaginationBar
                  page={page}
                  pageSize={pageSize}
                  total={filteredCatalog.length}
                  onPageChange={setPage}
                  onPageSizeChange={(sz) => {
                    setPageSize(sz);
                    setPage(0);
                  }}
                  pageSizeOptions={[24, 48, 96]}
                />
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {brainSubTab === "compare" && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
            <div className="space-y-1.5">
              <CardTitle>Side-by-Side Comparison ({compareModels.length}/4)</CardTitle>
              <CardDescription>
                Pick up to 4 models or load a quick preset to compare pricing, context, and telemetry.
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button variant="outline" size="sm" onClick={() => applyPreset("code")}>
                Top 3 Code
              </Button>
              <Button variant="outline" size="sm" onClick={() => applyPreset("chat")}>
                Top 3 Chat
              </Button>
              <Button variant="outline" size="sm" onClick={() => applyPreset("free")}>
                Top 3 Free ($0)
              </Button>
              {compareIds.length > 0 && (
                <Button variant="ghost" size="sm" onClick={() => setCompareIds([])}>
                  Clear
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {[0, 1, 2, 3].map((slotIdx) => {
                const selectedId = compareIds[slotIdx] ?? "";
                return (
                  <Select
                    key={slotIdx}
                    value={selectedId || "__empty__"}
                    onValueChange={(val) => {
                      if (val === "__empty__") {
                        if (selectedId) toggleCompare(selectedId);
                        return;
                      }
                      setCompareIds((prev) => {
                        const next = prev.filter((id) => id !== val);
                        if (slotIdx < next.length) {
                          next[slotIdx] = val;
                        } else {
                          next.push(val);
                        }
                        return next.slice(0, 4);
                      });
                    }}
                  >
                    <SelectTrigger className="h-8 text-xs" aria-label={`Compare slot ${slotIdx + 1}`}>
                      <SelectValue placeholder={`Select Model ${slotIdx + 1}`} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__empty__">— Slot {slotIdx + 1} (Empty) —</SelectItem>
                      {allCatalogList.slice(0, 120).map((m) => (
                        <SelectItem key={m.id} value={m.id}>
                          {m.name} ({fmtPrice(m.prompt_usd_1m, m.prompt_inr_1m)})
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                );
              })}
            </div>

            {compareModels.length === 0 ? (
              <EmptyState
                icon={Scale}
                title="Select models to compare"
                description="Choose 2–4 models from the slots above or click a preset like Top 3 Code."
                action={
                  <Button variant="outline" size="sm" onClick={() => applyPreset("code")}>
                    Load Top 3 Code
                  </Button>
                }
              />
            ) : (
              <ModelCompareMatrix
                models={compareModels}
                onRemoveModel={toggleCompare}
                onUseInChat={onUseInChat}
              />
            )}
          </CardContent>
        </Card>
      )}

      {brainSubTab !== "compare" && compareModels.length > 0 && (
        <div className="sticky bottom-3 z-20 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-card/95 px-4 py-2.5 shadow-lg backdrop-blur">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <Scale className="h-3.5 w-3.5 text-emerald-500" />
            <span className="font-medium">Compare ({compareModels.length}/4):</span>
            {compareModels.map((m) => (
              <Badge key={m.id} variant="secondary" className="gap-1 font-mono text-[11px]">
                {m.name}
                <button
                  type="button"
                  aria-label={`Remove ${m.id}`}
                  onClick={() => toggleCompare(m.id)}
                  className="ml-0.5 rounded hover:text-destructive"
                >
                  <X className="h-3 w-3" />
                </button>
              </Badge>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="sm" onClick={() => setCompareIds([])}>
              Clear
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={compareModels.length < 2}
              onClick={() => setBrainSubTab("compare")}
            >
              Open Compare Page
            </Button>
            <Button
              size="sm"
              disabled={compareModels.length < 2}
              onClick={() => setCompareOpen(true)}
            >
              Quick Modal ({compareModels.length})
            </Button>
          </div>
        </div>
      )}

      <ModelCompareDialog
        models={compareModels}
        open={compareOpen}
        onOpenChange={setCompareOpen}
        onRemoveModel={toggleCompare}
        onClearAll={() => setCompareIds([])}
        onUseInChat={onUseInChat}
      />
    </div>
  );
}
