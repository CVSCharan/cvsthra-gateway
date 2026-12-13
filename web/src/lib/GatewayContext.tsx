import { useCallback, useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import {
  apiFetch,
  getStoredKey,
  setStoredKey,
  type BrainSubTab,
  type ChatSessionDetail,
  type ChatSessionSummary,
  type CurrencyCode,
  type DailyMetric,
  type EventsResponse,
  type FreeModel,
  type HealthResponse,
  type IdeSubTab,
  type MasterBrainResponse,
  type ProfileEntry,
  type ProfilesSubTab,
  type SpendResponse,
  type SpendSubTab,
  type TabId,
  type WorktreeItem,
} from "@/lib/api";
import { GatewayContext, type BanditRankings } from "@/lib/useGateway";
import { useParallelTasks } from "@/lib/useParallelTasks";

const VALID_TABS = new Set<TabId>(["home", "chat", "spend", "brain", "profiles", "ide", "logs"]);
const VALID_SPEND_SUBTABS = new Set<SpendSubTab>(["overview", "ledger", "insights"]);
const VALID_BRAIN_SUBTABS = new Set<BrainSubTab>(["top", "catalog", "compare", "model"]);
const VALID_PROFILES_SUBTABS = new Set<ProfilesSubTab>(["routes", "testing"]);
const VALID_IDE_SUBTABS = new Set<IdeSubTab>(["setup", "logs"]);

function readTabFromHash(): TabId {
  if (typeof window === "undefined") return "chat";
  const parts = window.location.hash.replace(/^#/, "").split("/");
  if (parts[0] === "ide" && parts[1] === "logs") return "logs";
  const base = parts[0] as TabId;
  return VALID_TABS.has(base) ? base : "chat";
}

function readSpendSubTabFromHash(): SpendSubTab {
  if (typeof window === "undefined") return "overview";
  const parts = window.location.hash.replace(/^#/, "").split("/");
  const sub = parts[1] as SpendSubTab | undefined;
  return parts[0] === "spend" && sub && VALID_SPEND_SUBTABS.has(sub) ? sub : "overview";
}

function readBrainSubTabFromHash(): BrainSubTab {
  if (typeof window === "undefined") return "top";
  const parts = window.location.hash.replace(/^#/, "").split("/");
  const sub = parts[1] as BrainSubTab | undefined;
  return parts[0] === "brain" && sub && VALID_BRAIN_SUBTABS.has(sub) ? sub : "top";
}

function readModelSlugFromHash(): string | null {
  if (typeof window === "undefined") return null;
  const raw = window.location.hash.replace(/^#/, "");
  if (!raw.startsWith("brain/model/")) return null;
  const slug = decodeURIComponent(raw.slice("brain/model/".length)).trim();
  return slug || null;
}

function readProfilesSubTabFromHash(): ProfilesSubTab {
  if (typeof window === "undefined") return "routes";
  const parts = window.location.hash.replace(/^#/, "").split("/");
  const sub = parts[1] as ProfilesSubTab | undefined;
  return parts[0] === "profiles" && sub && VALID_PROFILES_SUBTABS.has(sub) ? sub : "routes";
}

function readIdeSubTabFromHash(): IdeSubTab {
  if (typeof window === "undefined") return "setup";
  const parts = window.location.hash.replace(/^#/, "").split("/");
  const sub = parts[1] as IdeSubTab | undefined;
  return parts[0] === "ide" && sub && VALID_IDE_SUBTABS.has(sub) ? sub : "setup";
}

function readStoredCurrency(): CurrencyCode {
  if (typeof window === "undefined") return "USD";
  return localStorage.getItem("orp_currency") === "INR" ? "INR" : "USD";
}

export function GatewayProvider({ children }: { children: ReactNode }) {
  const [tab, setTabState] = useState<TabId>(readTabFromHash);
  const [spendSubTab, setSpendSubTabState] = useState<SpendSubTab>(readSpendSubTabFromHash);
  const [brainSubTab, setBrainSubTabState] = useState<BrainSubTab>(readBrainSubTabFromHash);
  const [selectedModelSlug, setSelectedModelSlug] = useState<string | null>(readModelSlugFromHash);
  const [profilesSubTab, setProfilesSubTabState] =
    useState<ProfilesSubTab>(readProfilesSubTabFromHash);
  const [ideSubTab, setIdeSubTabState] = useState<IdeSubTab>(readIdeSubTabFromHash);
  const [currency, setCurrencyState] = useState<CurrencyCode>(readStoredCurrency);
  const [apiKey, setApiKey] = useState<string>(() => getStoredKey());
  const [keyInput, setKeyInput] = useState<string>(() => getStoredKey());
  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [spend, setSpend] = useState<SpendResponse | null>(null);
  const [daily, setDaily] = useState<DailyMetric[]>([]);
  const [profiles, setProfiles] = useState<Record<string, ProfileEntry>>({});
  const [events, setEvents] = useState<EventsResponse | null>(null);
  const [rankings, setRankings] = useState<BanditRankings>({});
  const [freeModels, setFreeModels] = useState<FreeModel[]>([]);
  const [masterBrain, setMasterBrain] = useState<MasterBrainResponse | null>(null);
  const [worktrees, setWorktrees] = useState<WorktreeItem[]>([]);
  const [activeChatId, setActiveChatId] = useState("web-ui-1");
  const [savedChats, setSavedChats] = useState<ChatSessionSummary[]>([]);
  const [selectedChatModel, setSelectedChatModel] = useState("router/auto");

  const setTab = useCallback(
    (next: TabId) => {
      setTabState(next);
      if (typeof window !== "undefined") {
        let targetHash: string = next;
        if (next === "spend" && spendSubTab !== "overview") targetHash = `spend/${spendSubTab}`;
        if (next === "brain") {
          if (brainSubTab === "model" && selectedModelSlug) {
            targetHash = `brain/model/${selectedModelSlug}`;
          } else if (brainSubTab !== "top") {
            targetHash = `brain/${brainSubTab}`;
          }
        }
        if (next === "profiles" && profilesSubTab !== "routes") {
          targetHash = `profiles/${profilesSubTab}`;
        }
        if (next === "ide" && ideSubTab !== "setup") targetHash = `ide/${ideSubTab}`;
        if (window.location.hash !== `#${targetHash}`) {
          window.location.hash = targetHash;
        }
      }
    },
    [spendSubTab, brainSubTab, selectedModelSlug, profilesSubTab, ideSubTab],
  );

  const setSpendSubTab = useCallback((next: SpendSubTab) => {
    setTabState("spend");
    setSpendSubTabState(next);
    if (typeof window !== "undefined") {
      const targetHash = next === "overview" ? "spend" : `spend/${next}`;
      if (window.location.hash !== `#${targetHash}`) {
        window.location.hash = targetHash;
      }
    }
  }, []);

  const setBrainSubTab = useCallback(
    (next: BrainSubTab) => {
      setTabState("brain");
      setBrainSubTabState(next);
      if (typeof window !== "undefined") {
        const targetHash =
          next === "top"
            ? "brain"
            : next === "model" && selectedModelSlug
              ? `brain/model/${selectedModelSlug}`
              : `brain/${next}`;
        if (window.location.hash !== `#${targetHash}`) {
          window.location.hash = targetHash;
        }
      }
    },
    [selectedModelSlug],
  );

  const openModelDetail = useCallback((slug: string) => {
    setSelectedModelSlug(slug);
    setTabState("brain");
    setBrainSubTabState("model");
    if (typeof window !== "undefined") {
      const targetHash = `brain/model/${slug}`;
      if (window.location.hash !== `#${targetHash}`) {
        window.location.hash = targetHash;
      }
    }
  }, []);

  const setProfilesSubTab = useCallback((next: ProfilesSubTab) => {
    setTabState("profiles");
    setProfilesSubTabState(next);
    if (typeof window !== "undefined") {
      const targetHash = next === "routes" ? "profiles" : `profiles/${next}`;
      if (window.location.hash !== `#${targetHash}`) {
        window.location.hash = targetHash;
      }
    }
  }, []);

  const setIdeSubTab = useCallback((next: IdeSubTab) => {
    setTabState("ide");
    setIdeSubTabState(next);
    if (typeof window !== "undefined") {
      const targetHash = next === "setup" ? "ide" : `ide/${next}`;
      if (window.location.hash !== `#${targetHash}`) {
        window.location.hash = targetHash;
      }
    }
  }, []);

  const setCurrency = useCallback((next: CurrencyCode) => {
    setCurrencyState(next);
    if (typeof window !== "undefined") {
      localStorage.setItem("orp_currency", next);
    }
  }, []);

  useEffect(() => {
    const onHash = () => {
      setTabState(readTabFromHash());
      setBrainSubTabState(readBrainSubTabFromHash());
      setSelectedModelSlug(readModelSlugFromHash());
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      const r = await fetch("/health");
      if (r.ok) setHealth((await r.json()) as HealthResponse);
    } catch {
      setHealth(null);
    }
  }, []);

  const refreshAll = useCallback(
    async (overrideKey?: string) => {
      await refreshHealth();
      let k = (overrideKey ?? apiKey).trim();
      if (overrideKey && overrideKey.trim()) {
        localStorage.removeItem("orp_manual_disconnect");
      }
      if (!k && localStorage.getItem("orp_manual_disconnect") !== "1") {
        try {
          const localRes = await fetch("/api/local-session");
          if (localRes.ok) {
            const ls = (await localRes.json()) as {
              auto_connect?: boolean;
              gateway_api_key?: string;
            };
            if (ls.auto_connect && ls.gateway_api_key) {
              k = ls.gateway_api_key.trim();
              setStoredKey(k);
              setApiKey(k);
              setKeyInput(k);
            }
          }
        } catch {
          // ignore local-session fallback failure
        }
      }
      if (!k) {
        setConnected(false);
        return;
      }
      setConnecting(true);
      try {
        const [sp, prof, ev, ban, fm, dy, wt, mb, ch] = await Promise.all([
          apiFetch<SpendResponse>("/api/spend", k),
          apiFetch<{ profiles: Record<string, ProfileEntry> }>("/api/profiles", k),
          apiFetch<EventsResponse>("/api/events", k),
          apiFetch<{ rankings: BanditRankings }>("/api/bandit", k),
          apiFetch<{ models: FreeModel[] }>("/api/free-models", k),
          apiFetch<{ days: DailyMetric[] }>("/api/analytics/daily?days=14", k),
          apiFetch<{ worktrees: WorktreeItem[] }>("/api/worktrees", k),
          apiFetch<MasterBrainResponse>("/api/master-brain", k),
          apiFetch<{ chats: ChatSessionSummary[] }>("/api/chats", k).catch(() => ({ chats: [] })),
        ]);
        setSpend(sp);
        setProfiles(prof.profiles || {});
        setEvents(ev);
        setRankings(ban.rankings || {});
        setFreeModels(fm.models || []);
        setDaily(dy.days || []);
        setWorktrees(wt.worktrees || []);
        setMasterBrain(mb);
        setSavedChats(ch.chats || []);
        setConnected(true);
      } catch (err) {
        if (!overrideKey && localStorage.getItem("orp_manual_disconnect") !== "1") {
          try {
            const localRes = await fetch("/api/local-session");
            if (localRes.ok) {
              const ls = (await localRes.json()) as {
                auto_connect?: boolean;
                gateway_api_key?: string;
              };
              if (ls.auto_connect && ls.gateway_api_key && ls.gateway_api_key.trim() !== k) {
                const healed = ls.gateway_api_key.trim();
                setStoredKey(healed);
                setApiKey(healed);
                setKeyInput(healed);
                return;
              }
            }
          } catch {
            // ignore
          }
        }
        setConnected(false);
        toast.error(`Auth/API error: ${(err as Error).message}`);
      } finally {
        setConnecting(false);
      }
    },
    [apiKey, refreshHealth],
  );

  useEffect(() => {
    let active = true;
    void (async () => {
      if (active) await refreshAll();
    })();
    return () => {
      active = false;
    };
  }, [refreshAll]);

  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState === "visible") {
        void refreshHealth();
      }
    };
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshHealth();
      }
    }, 30_000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [refreshHealth]);

  const disconnect = useCallback(() => {
    localStorage.setItem("orp_manual_disconnect", "1");
    sessionStorage.removeItem("orp_manual_disconnect");
    setStoredKey("");
    setApiKey("");
    setKeyInput("");
    setConnected(false);
    setSpend(null);
    setProfiles({});
    toast.info("Disconnected from ORP Gateway.");
  }, []);

  const parallel = useParallelTasks(() => refreshAll());

  const refreshFreeModels = useCallback(async () => {
    if (!apiKey) return;
    const [res, mb] = await Promise.all([
      apiFetch<{ models: FreeModel[] }>("/api/free-models?refresh=true", apiKey),
      apiFetch<MasterBrainResponse>("/api/master-brain/refresh", apiKey, { method: "POST" }),
    ]);
    setFreeModels(res.models || []);
    setMasterBrain(mb);
  }, [apiKey]);

  const refreshChats = useCallback(async () => {
    if (!apiKey) return;
    try {
      const res = await apiFetch<{ chats: ChatSessionSummary[] }>("/api/chats", apiKey);
      setSavedChats(res.chats || []);
    } catch {
      // ignore when disconnected
    }
  }, [apiKey]);

  const selectChat = useCallback(
    async (id: string) => {
      setActiveChatId(id);
      setTab("chat");
      if (!apiKey || parallel.streamingSessions[id] || parallel.chatBuffers[id]?.length) return;
      try {
        const detail = await apiFetch<ChatSessionDetail>(
          `/api/chats/${encodeURIComponent(id)}`,
          apiKey,
        );
        setSelectedChatModel(detail.model || "router/auto");
        parallel.setSessionMessages(
          id,
          (detail.messages || []).map((m) => ({
            id: String(m.id),
            role: m.role,
            content: m.content,
            meta: m.meta ?? undefined,
          })),
        );
      } catch (err) {
        toast.error((err as Error).message);
      }
    },
    [apiKey, parallel, setTab],
  );

  const newChat = useCallback(() => {
    const id = `web-ui-${Date.now().toString(36).slice(-4)}`;
    setActiveChatId(id);
    setTab("chat");
  }, [setTab]);

  const deleteChat = useCallback(
    async (id: string) => {
      if (!apiKey) return;
      try {
        await apiFetch(`/api/chats/${encodeURIComponent(id)}`, apiKey, { method: "DELETE" });
        if (activeChatId === id) {
          setActiveChatId("web-ui-1");
        }
        await refreshChats();
        toast.success("Chat deleted");
      } catch (err) {
        toast.error((err as Error).message);
      }
    },
    [activeChatId, apiKey, refreshChats],
  );

  return (
    <GatewayContext.Provider
      value={{
        tab,
        setTab,
        spendSubTab,
        setSpendSubTab,
        brainSubTab,
        setBrainSubTab,
        selectedModelSlug,
        openModelDetail,
        profilesSubTab,
        setProfilesSubTab,
        ideSubTab,
        setIdeSubTab,
        currency,
        setCurrency,
        apiKey,
        setApiKey,
        keyInput,
        setKeyInput,
        connected,
        disconnect,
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
        refreshChats,
        selectChat,
        newChat,
        deleteChat,
        selectedChatModel,
        setSelectedChatModel,
        refreshAll,
        refreshFreeModels,
        parallel,
      }}
    >
      {children}
    </GatewayContext.Provider>
  );
}
