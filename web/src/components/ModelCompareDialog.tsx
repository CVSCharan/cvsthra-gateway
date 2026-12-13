import { CheckCircle2, MessageSquare, Scale, Sparkles, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { DottedMeter } from "@/components/ui/dotted-meter";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatPrice1M, type MasterBrainModel } from "@/lib/api";
import { useGateway } from "@/lib/useGateway";

interface ModelCompareDialogProps {
  models: MasterBrainModel[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRemoveModel: (modelId: string) => void;
  onClearAll: () => void;
  onUseInChat?: (modelId: string) => void;
}

function fmtTokens(count?: number | null): string {
  if (!count || count <= 0) return "—";
  if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
  if (count >= 1000) return `${Math.round(count / 1000)}k`;
  return String(count);
}

export function ModelCompareMatrix({
  models,
  onRemoveModel,
  onUseInChat,
}: {
  models: MasterBrainModel[];
  onRemoveModel: (modelId: string) => void;
  onUseInChat?: (modelId: string) => void;
}) {
  const { currency, masterBrain } = useGateway();
  const usdInrRate = masterBrain?.usd_inr_rate ?? 84.5;

  if (models.length === 0) return null;

  const maxScore = Math.max(...models.map((m) => m.master_score));
  const maxContext = Math.max(...models.map((m) => m.context_length), 1);
  const turnCosts = models.map(
    (m) => (m.prompt_usd_1m * 20_000 + m.completion_usd_1m * 2_000) / 1_000_000,
  );
  const minTurnUsd = Math.min(...turnCosts);
  const maxTurnUsd = Math.max(...turnCosts, 0.0001);
  const SERIES_COLORS = [
    "bg-emerald-500",
    "bg-sky-500",
    "bg-amber-500",
    "bg-violet-500",
  ];
  const SERIES_DOTS = [
    "text-emerald-500",
    "text-sky-500",
    "text-amber-500",
    "text-violet-500",
  ];

  function fmtPrice(usd?: number, inr?: number): string {
    return formatPrice1M(usd, inr, currency, usdInrRate);
  }

  function estTurnCost(m: MasterBrainModel): { usd: number; label: string } {
    const usd = (m.prompt_usd_1m * 20_000 + m.completion_usd_1m * 2_000) / 1_000_000;
    if (usd === 0) return { usd: 0, label: currency === "INR" ? "₹0" : "$0" };
    if (currency === "INR") {
      return { usd, label: `₹${(usd * usdInrRate).toFixed(3)}` };
    }
    return { usd, label: `$${usd.toFixed(4)}` };
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="rounded-xl border border-border bg-muted/20 p-3.5 space-y-3">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold">Weighted Score Comparison</span>
            <span className="font-mono text-[10px] text-muted-foreground">0 – 100 scale</span>
          </div>
          <div className="space-y-2.5">
            {models.map((m, idx) => (
              <div key={m.id} className="space-y-1">
                <div className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="flex min-w-0 items-center gap-1.5 font-medium">
                    <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${SERIES_COLORS[idx % 4]}`} />
                    <span className="truncate">{m.name}</span>
                  </span>
                  <span className={`font-mono font-semibold tabular-nums ${SERIES_DOTS[idx % 4]}`}>
                    {m.master_score}
                  </span>
                </div>
                <DottedMeter
                  percent={Math.min(100, Math.max(4, m.master_score))}
                  dots={24}
                  activeClass={SERIES_COLORS[idx % 4]}
                />
                <div className="flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] text-muted-foreground tabular-nums">
                  <span>Prior {m.breakdown.paper_prior}</span>
                  <span>Local {m.breakdown.local_reliability}</span>
                  <span>Specs {m.breakdown.capability}</span>
                  <span>Cost {m.breakdown.cost_efficiency}</span>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-border bg-muted/20 p-3.5 space-y-3">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold">Context Window &amp; Est. Turn Cost</span>
            <span className="font-mono text-[10px] text-muted-foreground">20k in / 2k out</span>
          </div>
          <div className="space-y-2.5">
            {models.map((m, idx) => {
              const ctxPct = Math.max(6, Math.round((m.context_length / maxContext) * 100));
              const est = estTurnCost(m);
              const costPct = est.usd === 0 ? 3 : Math.max(6, Math.round((est.usd / maxTurnUsd) * 100));
              return (
                <div key={m.id} className="space-y-1 text-[11px]">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium">{m.name}</span>
                    <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                      {fmtTokens(m.context_length)} ctx · {est.label}
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <DottedMeter
                      percent={ctxPct}
                      dots={14}
                      activeClass={SERIES_COLORS[idx % 4]}
                      title={`Context: ${fmtTokens(m.context_length)}`}
                    />
                    <DottedMeter
                      percent={costPct}
                      dots={14}
                      activeClass={SERIES_COLORS[idx % 4]}
                      title={`Est. Turn Cost: ${est.label}`}
                    />
                  </div>
                </div>
              );
            })}
          </div>
          <div className="flex items-center justify-between border-t border-border/60 pt-2 text-[10px] text-muted-foreground">
            <span>Left bar: Context capacity (longer = larger)</span>
            <span>Right bar: Est. turn cost (shorter = cheaper)</span>
          </div>
        </div>
      </div>

      <div className="overflow-x-auto">
      <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-44">Metric</TableHead>
                {models.map((m) => (
                  <TableHead key={m.id} className="min-w-44">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-1 font-semibold text-foreground">
                          {m.is_free && <Sparkles className="h-3 w-3 shrink-0 text-emerald-500" />}
                          <span className="truncate">{m.name}</span>
                        </div>
                        <div className="truncate font-mono text-[10px] font-normal text-muted-foreground">
                          {m.id}
                        </div>
                      </div>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`Remove ${m.id} from comparison`}
                        onClick={() => onRemoveModel(m.id)}
                        className="h-6 w-6 shrink-0"
                      >
                        <X className="h-3 w-3" />
                      </Button>
                    </div>
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody className="text-xs">
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Master Score</TableCell>
                {models.map((m) => (
                  <TableCell key={m.id}>
                    <Badge
                      variant={m.master_score === maxScore ? "success" : "secondary"}
                      className="font-mono"
                    >
                      {m.master_score} / 100
                    </Badge>
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Coding Level</TableCell>
                {models.map((m) => (
                  <TableCell key={m.id}>
                    <Badge variant="outline" className="font-mono">
                      {m.level}
                    </Badge>
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Context Window</TableCell>
                {models.map((m) => (
                  <TableCell
                    key={m.id}
                    className={`font-mono ${
                      m.context_length === maxContext
                        ? "font-semibold text-emerald-600 dark:text-emerald-400"
                        : ""
                    }`}
                  >
                    {fmtTokens(m.context_length)}
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Max Output</TableCell>
                {models.map((m) => (
                  <TableCell key={m.id} className="font-mono">
                    {fmtTokens(m.max_completion_tokens)}
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">
                  Input / Output (1M · {currency})
                </TableCell>
                {models.map((m) => (
                  <TableCell key={m.id} className="font-mono">
                    {fmtPrice(m.prompt_usd_1m, m.prompt_inr_1m)} /{" "}
                    {fmtPrice(m.completion_usd_1m, m.completion_inr_1m)}
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">
                  Est. Coding Turn (20k/2k)
                </TableCell>
                {models.map((m) => {
                  const est = estTurnCost(m);
                  const best = Math.abs(est.usd - minTurnUsd) < 1e-9;
                  return (
                    <TableCell
                      key={m.id}
                      className={`font-mono ${
                        best ? "font-semibold text-emerald-600 dark:text-emerald-400" : ""
                      }`}
                    >
                      {est.label}
                    </TableCell>
                  );
                })}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">
                  Cache Read (1M · {currency})
                </TableCell>
                {models.map((m) => (
                  <TableCell key={m.id} className="font-mono">
                    {(m.cache_read_usd_1m ?? 0) > 0
                      ? fmtPrice(m.cache_read_usd_1m, m.cache_read_inr_1m)
                      : "—"}
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Modalities</TableCell>
                {models.map((m) => (
                  <TableCell key={m.id} className="font-mono text-[11px]">
                    {(m.input_modalities ?? ["text"]).join("+")} →{" "}
                    {(m.output_modalities ?? ["text"]).join("+")}
                  </TableCell>
                ))}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Capabilities</TableCell>
                {models.map((m) => {
                  const params = new Set(m.supported_parameters);
                  const caps = ["tools", "reasoning", "structured_outputs"].filter((c) =>
                    params.has(c),
                  );
                  return (
                    <TableCell key={m.id}>
                      <div className="flex flex-wrap gap-1">
                        {caps.length > 0 ? (
                          caps.map((c) => (
                            <Badge key={c} variant="secondary" className="font-mono text-[10px]">
                              {c}
                            </Badge>
                          ))
                        ) : (
                          <span className="text-muted-foreground">standard</span>
                        )}
                      </div>
                    </TableCell>
                  );
                })}
              </TableRow>
              <TableRow>
                <TableCell className="font-medium text-muted-foreground">Local Telemetry</TableCell>
                {models.map((m) => {
                  const pulls = m.local_telemetry?.pulls ?? 0;
                  const ok = m.local_telemetry?.successes ?? 0;
                  const smoke = m.local_telemetry?.smoke_passed ?? false;
                  return (
                    <TableCell key={m.id} className="space-y-1 font-mono text-[11px]">
                      <div>
                        {pulls > 0 ? `${pulls} calls · ${Math.round((ok / pulls) * 100)}% ok` : "No local calls"}
                      </div>
                      {smoke && (
                        <Badge variant="success" className="gap-1 text-[10px]">
                          <CheckCircle2 className="h-3 w-3" /> Smoke Passed
                        </Badge>
                      )}
                    </TableCell>
                  );
                })}
              </TableRow>
              {onUseInChat && (
                <TableRow>
                  <TableCell className="font-medium text-muted-foreground">Action</TableCell>
                  {models.map((m) => (
                    <TableCell key={m.id}>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => onUseInChat(m.id)}
                      >
                        <MessageSquare className="h-3.5 w-3.5" />
                        Use in Chat
                      </Button>
                    </TableCell>
                  ))}
                </TableRow>
              )}
            </TableBody>
      </Table>
      </div>
    </div>
  );
}

export function ModelCompareDialog({
  models,
  open,
  onOpenChange,
  onRemoveModel,
  onClearAll,
  onUseInChat,
}: ModelCompareDialogProps) {
  const { currency } = useGateway();
  if (models.length === 0) return null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        aria-label="Side-by-side model comparison"
        className="top-10 max-h-[88vh] max-w-5xl overflow-y-auto p-0"
      >
        <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-4">
          <div className="flex items-center gap-2">
            <Scale className="h-4 w-4 text-emerald-500" />
            <div>
              <h2 className="text-base font-semibold tracking-tight">
                Side-by-Side Model Comparison ({models.length}/4)
              </h2>
              <p className="text-xs text-muted-foreground">
                Compare Master Brain scores, FinOps pricing ({currency}), capabilities, and local
                gateway reliability.
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                onClearAll();
                onOpenChange(false);
              }}
            >
              Clear All
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Close model comparison"
              onClick={() => onOpenChange(false)}
              className="h-8 w-8"
            >
              <X className="h-4 w-4" />
            </Button>
          </div>
        </div>
        <div className="p-4">
          <ModelCompareMatrix
            models={models}
            onRemoveModel={onRemoveModel}
            onUseInChat={
              onUseInChat
                ? (id) => {
                    onOpenChange(false);
                    onUseInChat(id);
                  }
                : undefined
            }
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}
