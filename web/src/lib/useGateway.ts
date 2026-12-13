import { createContext, useContext } from "react";
import type {
  BrainSubTab,
  ChatSessionSummary,
  CurrencyCode,
  DailyMetric,
  EventsResponse,
  FreeModel,
  HealthResponse,
  IdeSubTab,
  MasterBrainResponse,
  ProfileEntry,
  ProfilesSubTab,
  SpendResponse,
  SpendSubTab,
  TabId,
  WorktreeItem,
} from "@/lib/api";
import type { useParallelTasks } from "@/lib/useParallelTasks";

export type BanditRankings = Record<
  string,
  Array<{ model: string; ucb_score: number; mean_reward: number; pulls: number }>
>;

export interface GatewayContextValue {
  tab: TabId;
  setTab: (next: TabId) => void;
  spendSubTab: SpendSubTab;
  setSpendSubTab: (next: SpendSubTab) => void;
  brainSubTab: BrainSubTab;
  setBrainSubTab: (next: BrainSubTab) => void;
  selectedModelSlug: string | null;
  openModelDetail: (slug: string) => void;
  profilesSubTab: ProfilesSubTab;
  setProfilesSubTab: (next: ProfilesSubTab) => void;
  ideSubTab: IdeSubTab;
  setIdeSubTab: (next: IdeSubTab) => void;
  currency: CurrencyCode;
  setCurrency: (next: CurrencyCode) => void;
  apiKey: string;
  setApiKey: (next: string) => void;
  keyInput: string;
  setKeyInput: (next: string) => void;
  connected: boolean;
  disconnect: () => void;
  connecting: boolean;
  health: HealthResponse | null;
  spend: SpendResponse | null;
  daily: DailyMetric[];
  profiles: Record<string, ProfileEntry>;
  events: EventsResponse | null;
  rankings: BanditRankings;
  freeModels: FreeModel[];
  masterBrain: MasterBrainResponse | null;
  setMasterBrain: (next: MasterBrainResponse | null) => void;
  worktrees: WorktreeItem[];
  activeChatId: string;
  setActiveChatId: (id: string) => void;
  savedChats: ChatSessionSummary[];
  refreshChats: () => Promise<void>;
  selectChat: (id: string) => Promise<void>;
  newChat: () => void;
  deleteChat: (id: string) => Promise<void>;
  selectedChatModel: string;
  setSelectedChatModel: (model: string) => void;
  refreshAll: (overrideKey?: string) => Promise<void>;
  refreshFreeModels: () => Promise<void>;
  parallel: ReturnType<typeof useParallelTasks>;
}

export const GatewayContext = createContext<GatewayContextValue | null>(null);

export function useGateway(): GatewayContextValue {
  const ctx = useContext(GatewayContext);
  if (!ctx) throw new Error("useGateway must be used inside GatewayProvider");
  return ctx;
}
