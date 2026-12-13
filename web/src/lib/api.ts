export interface HealthResponse {
  status: string;
  profiles_loaded: number;
  month_spend_usd: number;
  soft_alert_usd: number;
  monthly_cap_usd: number;
}

export interface SpendResponse {
  month: string;
  spent_usd: number;
  soft_alert_usd: number;
  hard_cap_usd: number;
  total_requests: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cached_tokens: number;
  by_role: Array<{ role: string; requests: number; cost_usd: number; cached_tokens: number }>;
  by_model: Array<{ model: string; requests: number; cost_usd: number; cached_tokens: number }>;
  openrouter_key?: {
    usage?: number;
    usage_monthly?: number;
    limit?: number | null;
    limit_remaining?: number | null;
  } | null;
}

export interface DailyMetric {
  date: string;
  requests: number;
  cost_usd: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  cache_hit_pct: number;
  fallbacks: number;
  loops: number;
}

export interface ProfileEntry {
  description?: string;
  model: string;
  fallbacks?: string[];
  max_tokens: number;
  prompt_caching?: boolean;
  temperature?: number;
}

export interface FreeModel {
  id: string;
  name?: string;
  context_length?: number;
}

export interface WorktreeItem {
  task: string;
  branch: string;
  path: string;
  requests: number;
  cost_usd: number;
}

export interface SavedWorkspaceSummary {
  id: string;
  name: string;
  imported: boolean;
  folder_count: number;
  active: boolean;
}

export interface HermesStatus {
  installed: boolean;
  connected: boolean;
  binary_path: string | null;
  version: string | null;
}

export interface CustomProviderItem {
  id: string;
  name: string;
  base_url: string;
  api_format: string;
  models: string[];
  key_set: boolean;
  key_hint: string;
}

export interface McpServerItem {
  id: string;
  transport: "stdio" | "http";
  command: string;
  args: string[];
  url: string;
  env_keys: string[];
  env_masked: Record<string, string>;
  enabled: boolean;
  tool_count: number;
  est_schema_tokens: number;
  tools: string[];
}

export interface McpRegistryResponse {
  servers: McpServerItem[];
  total_enabled_schema_tokens: number;
  high_overhead_warning: boolean;
}

export interface ActiveWorkspace {
  id?: string | null;
  active?: boolean;
  name: string;
  imported: boolean;
  folders: Array<{ id: string; name: string; path: string; branch?: string | null }>;
  detected_files: string[];
  rules_file?: string | null;
  workspaces?: SavedWorkspaceSummary[];
}

export interface EventsResponse {
  requests: Array<{
    timestamp: string;
    role: string;
    model: string;
    prompt_tokens: number;
    completion_tokens: number;
    cached_tokens: number;
    cost_usd: number;
    status: number;
  }>;
  loop_events: Array<{
    timestamp: string;
    session_id: string;
    action: string;
    role?: string;
    repeat_hash: string;
  }>;
  smoke_runs: Array<{
    model: string;
    tool_call_ok: boolean;
    diff_edit_ok: boolean;
    json_mode_ok: boolean;
    reasoning_ok: boolean;
    passed: boolean;
  }>;
  catalog_snapshots: Array<{
    timestamp: string;
    model_count: number;
    diff_summary: string;
  }>;
}

export function getStoredKey(): string {
  return localStorage.getItem("orp_gateway_key") || "";
}

export function setStoredKey(key: string): void {
  localStorage.setItem("orp_gateway_key", key.trim());
}

export function authHeaders(key: string): Record<string, string> {
  return {
    Authorization: `Bearer ${key}`,
    "Content-Type": "application/json",
  };
}

export interface LedgerItem {
  id: number;
  timestamp: string;
  session_id?: string | null;
  task_id?: string | null;
  role: string;
  model: string;
  provider?: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  cost_usd: number;
  latency_ms: number;
  status: number;
  fallback_used: number;
  generation_id?: string | null;
}

export interface LedgerResponse {
  total: number;
  window_cost_usd: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  usd_inr_rate: number;
  retention_days: number;
  items: LedgerItem[];
}

export interface ChatSessionSummary {
  id: string;
  title: string;
  model: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatSessionDetail extends ChatSessionSummary {
  messages: Array<{
    id: number;
    role: "user" | "assistant";
    content: string;
    meta?: string | null;
    created_at: string;
  }>;
}

export type TabId = "home" | "chat" | "spend" | "brain" | "profiles" | "ide" | "logs";
export type SpendSubTab = "overview" | "ledger" | "insights";
export type BrainSubTab = "top" | "catalog" | "compare" | "model";
export type ProfilesSubTab = "routes" | "testing";
export type IdeSubTab = "setup" | "logs";

export interface ChatMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: string;
  images?: Array<{ name: string; dataUrl: string }>;
}

export interface RunningJob {
  id: string;
  label: string;
  kind: "chat" | "check" | "sync";
  targetTab: TabId;
  sessionId?: string;
  startedAt: string;
}

export interface AppNotification {
  id: string;
  title: string;
  detail: string;
  status: "success" | "error";
  targetTab: TabId;
  sessionId?: string;
  timestamp: string;
  read: boolean;
}

export interface FinOpsInsightsResponse {
  window_days: number;
  burn_rate: {
    active_days: number;
    avg_daily_usd: number;
    projected_month_usd: number;
    days_to_cap: number | null;
    high_context_count: number;
  };
  model_reliability: Array<{
    model: string;
    requests: number;
    avg_latency_ms: number;
    p95_latency_ms: number;
    error_rate_pct: number;
    fallback_rate_pct: number;
  }>;
  by_mode: Array<{
    mode: string;
    requests: number;
    cost_usd: number;
  }>;
  by_workspace?: Array<{
    workspace: string;
    requests: number;
    cost_usd: number;
  }>;
  top_sessions: Array<{
    session_id: string;
    requests: number;
    cost_usd: number;
  }>;
}

export type CurrencyCode = "USD" | "INR";

export interface MasterBrainModel {
  id: string;
  name: string;
  description?: string;
  created?: number | null;
  categories: string[];
  level: string;
  context_length: number;
  max_completion_tokens?: number | null;
  is_moderated?: boolean;
  tokenizer?: string | null;
  input_modalities?: string[];
  output_modalities?: string[];
  supported_parameters: string[];
  prompt_usd_1m: number;
  completion_usd_1m: number;
  cache_read_usd_1m?: number;
  prompt_inr_1m: number;
  completion_inr_1m: number;
  cache_read_inr_1m?: number;
  is_free: boolean;
  master_score: number;
  breakdown: {
    paper_prior: number;
    local_reliability: number;
    capability: number;
    cost_efficiency: number;
  };
  local_telemetry?: {
    pulls: number;
    successes: number;
    fallbacks: number;
    loops: number;
    smoke_passed: boolean;
  };
}

export interface ModelEndpointItem {
  provider_name: string;
  name: string;
  quantization: string;
  status?: number | null;
  context_length: number;
  max_completion_tokens?: number | null;
  uptime_last_30m?: number | null;
  latency_last_30m?: Record<string, number> | number | null;
  throughput_last_30m?: Record<string, number> | number | null;
  prompt_usd_1m: number;
  completion_usd_1m: number;
  prompt_inr_1m: number;
  completion_inr_1m: number;
}

export interface ModelEndpointsResponse {
  model: string;
  endpoints: ModelEndpointItem[];
}

export interface MasterBrainResponse {
  refreshed_at: string | null;
  total_models: number;
  usd_inr_rate: number;
  weights: Record<string, number>;
  categories: Record<
    string,
    {
      available_count: number;
      top: MasterBrainModel[];
      catalog: MasterBrainModel[];
    }
  >;
}

export function formatCost(usd: number, currency: CurrencyCode, usdInrRate = 84.5): string {
  if (currency === "INR") {
    return `₹${(usd * usdInrRate).toFixed(4)}`;
  }
  return `$${usd.toFixed(6)}`;
}

export function formatPrice1M(
  usd: number | undefined,
  inr: number | undefined,
  currency: CurrencyCode,
  usdInrRate = 84.5,
): string {
  const u = usd ?? 0;
  if (u === 0) return currency === "INR" ? "₹0" : "$0";
  if (currency === "INR") {
    const val = inr ?? u * usdInrRate;
    return `₹${val.toFixed(2)}`;
  }
  return `$${u.toFixed(2)}`;
}

export async function downloadWithAuth(path: string, key: string, filename: string): Promise<void> {
  const res = await fetch(path, {
    headers: { Authorization: `Bearer ${key}` },
  });
  if (!res.ok) {
    throw new Error(`Export failed (HTTP ${res.status})`);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export async function apiFetch<T>(
  path: string,
  key: string,
  init: RequestInit = {},
): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      ...authHeaders(key),
      ...(init.headers || {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || err.error?.message || detail;
    } catch {
      // ignore non-json error
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}
