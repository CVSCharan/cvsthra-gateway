"""Pydantic v2 response schemas for ORP/CVSTHRA Gateway JSON routes (Phase 1A PR 1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _FlexModel(BaseModel):
    """Base response model preserving backward-compatible extra keys."""

    model_config = ConfigDict(extra="allow")


class HealthResponse(_FlexModel):
    status: str
    profiles_loaded: int
    month_spend_usd: float
    soft_alert_usd: float
    monthly_cap_usd: float


class LocalSessionResponse(_FlexModel):
    auto_connect: bool
    gateway_api_key: str | None = None


class SpendSummaryResponse(_FlexModel):
    pass


class ActionResultResponse(_FlexModel):
    pass


class EventsResponse(_FlexModel):
    requests: list[dict[str, Any]]
    loop_events: list[dict[str, Any]]
    smoke_runs: list[dict[str, Any]]
    catalog_snapshots: list[dict[str, Any]]


class ProfilesResponse(_FlexModel):
    profiles: dict[str, Any]


class ProfileUpdateResponse(_FlexModel):
    pass


class BanditResponse(_FlexModel):
    pass


class FreeModelsResponse(_FlexModel):
    pass


class DoctorResponse(_FlexModel):
    pass


class BudgetResponse(_FlexModel):
    pass


class SettingsResponse(_FlexModel):
    pass


class ProvidersListResponse(_FlexModel):
    providers: list[dict[str, Any]]


class ProviderMutationResponse(_FlexModel):
    pass


class McpServersListResponse(_FlexModel):
    servers: list[dict[str, Any]]


class McpServerMutationResponse(_FlexModel):
    pass


class AnalyticsDailyResponse(_FlexModel):
    pass


class AnalyticsInsightsResponse(_FlexModel):
    pass


class LedgerResponse(_FlexModel):
    pass


class LedgerDeleteResponse(_FlexModel):
    pass


class ChatsListResponse(_FlexModel):
    chats: list[dict[str, Any]]


class ChatSessionResponse(_FlexModel):
    pass


class ChatDeleteResponse(_FlexModel):
    pass


class OptimizePromptResponse(_FlexModel):
    pass


class MasterBrainResponse(_FlexModel):
    pass


class MasterBrainEndpointsResponse(_FlexModel):
    pass


class ModelsListResponse(_FlexModel):
    object: str = "list"
    data: list[dict[str, Any]]


class ProviderAccountsResponse(_FlexModel):
    accounts: list[dict[str, Any]]


class ProviderAccountsSyncResponse(_FlexModel):
    synced: int
    accounts: list[dict[str, Any]]


class RouteDecisionResponse(_FlexModel):
    policy_version: str
    requested_model: str
    selected_account_id: str | None = None
    selected_provider: str | None = None
    selected_model: str | None = None
    quota_enforcement: str = "advisory"
    paid_fallback_permitted: bool
