import { Activity, Bell, Coins, Database, Send } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DottedMeter } from "@/components/ui/dotted-meter";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { InfoTip, Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatCost, type CurrencyCode, type DailyMetric, type SpendResponse } from "@/lib/api";

interface FinOpsOverviewProps {
  spend: SpendResponse | null;
  daily: DailyMetric[];
  currency: CurrencyCode;
  rate: number;
  liveStatus: string;
  busy: boolean;
  onSendTelegram: (endpoint: string, label: string) => Promise<void>;
}

export function FinOpsOverview({
  spend,
  daily,
  currency,
  rate,
  liveStatus,
  busy,
  onSendTelegram,
}: FinOpsOverviewProps) {
  const spent = spend?.spent_usd ?? 0;
  const soft = spend?.soft_alert_usd ?? 10;
  const cap = spend?.hard_cap_usd ?? 15;
  const pct = Math.min(100, cap > 0 ? (spent / cap) * 100 : 0);
  const cacheShare =
    spend && spend.total_prompt_tokens > 0
      ? Math.round((spend.total_cached_tokens / spend.total_prompt_tokens) * 100)
      : 0;

  const orderedDays = [...daily].reverse();
  const maxDayCost = Math.max(0.0001, ...orderedDays.map((d) => d.cost_usd || 0));

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between pb-1">
            <CardTitle className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              Month Spend
              <InfoTip
                label="Budget cap details"
                text={`$${soft.toFixed(2)} Soft Alert sends a Telegram warning; $${cap.toFixed(2)} Hard Cap blocks new paid calls.`}
              />
            </CardTitle>
            <Coins className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold font-mono">{formatCost(spent, currency, rate)}</div>
            <div className="mt-2">
              <DottedMeter
                percent={pct}
                dots={22}
                activeClass={spent >= soft ? "bg-amber-500" : "bg-primary"}
              />
            </div>
            <p className="mt-1.5 text-[11px] text-muted-foreground">
              Soft {formatCost(soft, currency, rate)} · Hard Cap {formatCost(cap, currency, rate)}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between pb-1">
            <CardTitle className="text-xs font-medium text-muted-foreground">Total Requests</CardTitle>
            <Activity className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold font-mono">{spend?.total_requests ?? 0}</div>
            <p className="mt-1.5 text-[11px] text-muted-foreground">
              Month {spend?.month ?? "current"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between pb-1">
            <CardTitle className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              Cached Share
              <InfoTip
                label="Prompt cache details"
                text="Percentage of prompt tokens served from provider prompt cache, reducing input cost."
              />
            </CardTitle>
            <Database className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold font-mono">{cacheShare}%</div>
            <p className="mt-1.5 text-[11px] text-muted-foreground">
              {(spend?.total_cached_tokens ?? 0).toLocaleString()} cached tokens
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between pb-1">
            <CardTitle className="text-xs font-medium text-muted-foreground">Budget Status</CardTitle>
            <Bell className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <Badge variant={spent >= cap ? "destructive" : spent >= soft ? "warning" : "success"}>
              {spent >= cap ? "HARD CAP" : spent >= soft ? "BUFFER ACTIVE" : "HEALTHY"}
            </Badge>
            <p className="mt-2 text-[11px] text-muted-foreground font-mono">
              {formatCost(Math.max(0, cap - spent), currency, rate)} remaining
            </p>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1.5">
            <CardTitle>OpenRouter Billing Ledger &amp; Telegram Alerts</CardTitle>
            <CardDescription className="font-mono">{liveStatus}</CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => void onSendTelegram("/api/actions/test-telegram", "Test Alert")}
                >
                  Test Alert
                </Button>
              </TooltipTrigger>
              <TooltipContent>Send a test alert to your configured Telegram chat</TooltipContent>
            </Tooltip>
            <Button
              size="sm"
              disabled={busy}
              onClick={() => void onSendTelegram("/api/actions/daily-digest", "Daily Digest")}
            >
              <Send className="h-3.5 w-3.5" />
              Daily Digest
            </Button>
          </div>
        </CardHeader>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Daily Spend (Last 14 Days)</CardTitle>
          <CardDescription>UTC daily spend, cache hit rate, fallbacks, and loop events.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="w-full overflow-x-auto rounded-lg border border-border bg-background/50 p-3">
            {orderedDays.length === 0 ? (
              <p className="py-6 text-center text-xs text-muted-foreground">
                No daily request telemetry recorded yet.
              </p>
            ) : (
              <svg viewBox="0 0 680 130" className="h-32 w-full min-w-115">
                <line x1="8" y1="100" x2="672" y2="100" className="stroke-border/60" strokeWidth="1" />
                {orderedDays.map((d, idx) => {
                  const slot = 660 / orderedDays.length;
                  const h = Math.max(4, Math.round((d.cost_usd / maxDayCost) * 90));
                  return (
                    <g key={d.date}>
                      <rect
                        x={10 + idx * slot + 3}
                        y={100 - h}
                        width={Math.max(10, slot - 8)}
                        height={h}
                        rx={4}
                        className="fill-primary/80 hover:fill-primary transition-colors"
                      >
                        <title>{`${d.date}: $${d.cost_usd.toFixed(4)} (${d.requests} reqs)`}</title>
                      </rect>
                      <text
                        x={10 + idx * slot + 3}
                        y={118}
                        fontSize="9"
                        className="fill-muted-foreground font-mono"
                      >
                        {d.date.slice(5)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            )}
          </div>

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Date</TableHead>
                <TableHead>Requests</TableHead>
                <TableHead>Cost ({currency})</TableHead>
                <TableHead>Cached %</TableHead>
                <TableHead>Fallbacks</TableHead>
                <TableHead>Loops</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {daily.map((d) => (
                <TableRow key={d.date}>
                  <TableCell className="font-mono">{d.date}</TableCell>
                  <TableCell>{d.requests}</TableCell>
                  <TableCell className="font-mono">{formatCost(d.cost_usd, currency, rate)}</TableCell>
                  <TableCell>{d.cache_hit_pct}%</TableCell>
                  <TableCell>{d.fallbacks}</TableCell>
                  <TableCell>{d.loops}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
