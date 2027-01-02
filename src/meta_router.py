"""Deterministic, explainable Meta Router core (Phase 1A PR 3).

Pure selection consumes sanitized ProviderAccountRecord metadata only and never
resolves raw credentials, reserves monetary budgets, or dispatches upstream calls.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.provider_pool import ProviderAccountRecord

POLICY_VERSION = "phase1a-v1"

_BILLING_RANK = {
    "local_inference": 0,
    "free_inference": 1,
    "promotional_credit": 2,
    "free_trial": 3,
    "byok": 4,
}
_HEALTH_RANK = {
    "healthy": 0,
    "degraded": 1,
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class RoutingRequest(BaseModel):
    """Normalized routing request for pure Meta Router evaluation."""

    model_config = ConfigDict(extra="forbid")

    requested_model: str = "router/auto"
    required_capabilities: list[
        Literal["streaming", "tools", "structured_output", "vision", "cancellation"]
    ] = Field(default_factory=list)
    local_only: bool = False
    free_only: bool = True
    paid_fallback_permitted: bool = False
    allow_unknown_capabilities: bool = True
    allow_unknown_quota: bool = True
    prefer_free: bool = True
    allowed_providers: list[str] | None = None
    correlation_id: str | None = None


class CandidateEvaluation(BaseModel):
    """Sanitized eligibility & ranking summary for a considered account."""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    provider: str
    billing_class: str
    health_status: str
    priority: int
    eligible: bool
    unknown_capabilities: list[str] = Field(default_factory=list)
    quota_confidence: str | None = None
    reason_codes: list[str] = Field(default_factory=list)


class CandidateRejection(BaseModel):
    """Explicit exclusion reason for an ineligible candidate account."""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    provider: str
    reason_code: str
    detail: str


class RouteDecision(BaseModel):
    """Auditable, secret-free route selection result."""

    model_config = ConfigDict(extra="forbid")

    policy_version: str = POLICY_VERSION
    requested_model: str
    selected_account_id: str | None = None
    selected_provider: str | None = None
    selected_model: str | None = None
    billing_class: str | None = None
    quota_enforcement: Literal["advisory"] = "advisory"
    paid_fallback_permitted: bool
    candidates_considered: list[CandidateEvaluation] = Field(default_factory=list)
    rejections: list[CandidateRejection] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    correlation_id: str | None = None
    decided_at: str


class FailureClassification(BaseModel):
    """Normalized failure taxonomy preserving unknown/ambiguous retry safety."""

    model_config = ConfigDict(extra="forbid")

    category: Literal[
        "local_pre_dispatch",
        "dns_resolution_failure",
        "connection_failure",
        "circuit_breaker_open",
        "invalid_request_4xx",
        "auth_401",
        "billing_402",
        "policy_403",
        "rate_limit_429",
        "upstream_502_503_504",
        "provider_5xx",
        "ambiguous_upstream_timeout",
        "partial_stream",
        "confirmed_complete",
        "unknown",
    ]
    health_status: Literal["healthy", "degraded", "cooldown", "auth_error", "restricted"]
    retry_safe: bool | None
    disposition: Literal["transient", "terminal", "reconcile_required"] = "transient"
    scope: Literal["account", "model", "workspace", "network", "request", "unknown"]
    cooldown_until: str | None = None
    detail: str


def _check_capabilities(
    acct: ProviderAccountRecord,
    required: list[str],
    *,
    allow_unknown: bool,
) -> tuple[bool, list[str], str | None]:
    caps = acct.capabilities
    cap_map = {
        "streaming": caps.supports_streaming,
        "tools": caps.supports_tools,
        "structured_output": caps.supports_structured_output,
        "vision": caps.supports_vision,
        "cancellation": caps.supports_cancellation,
    }
    unknowns: list[str] = []
    for req in required:
        val = cap_map.get(req)
        if val is False:
            return False, unknowns, f"capability_unsupported:{req}"
        if val is None:
            if not allow_unknown:
                return False, unknowns, f"capability_unknown_disallowed:{req}"
            unknowns.append(req)
    return True, unknowns, None


def _check_advisory_quota(
    acct: ProviderAccountRecord,
    *,
    allow_unknown_quota: bool,
) -> tuple[bool, str | None, str | None]:
    if not acct.usage_windows:
        if not allow_unknown_quota and acct.billing_class != "local_inference":
            return False, None, "quota_unknown_disallowed"
        return True, None, None

    # Prefer verified/most-restrictive window
    for win in acct.usage_windows:
        if win.remaining_value is not None and win.remaining_value <= 0.0:
            return False, win.confidence, f"quota_exhausted:{win.window_type}"
    top_conf = acct.usage_windows[0].confidence
    if all(w.remaining_value is None for w in acct.usage_windows) and not allow_unknown_quota:
        return False, top_conf, "quota_unknown_disallowed"
    return True, top_conf, None


def select_route(
    request: RoutingRequest,
    accounts: list[ProviderAccountRecord],
    *,
    now: datetime | None = None,
) -> RouteDecision:
    """Select an eligible route deterministically without resolving raw secrets."""
    current_time = now or _utc_now()
    now_iso = current_time.isoformat()

    # Preserve explicit non-router model requests when no pool override is needed
    explicit_prefix = (
        request.requested_model.startswith("custom:")
        or "/" in request.requested_model
        and not request.requested_model.startswith("router/")
    )

    considered: list[CandidateEvaluation] = []
    rejections: list[CandidateRejection] = []
    eligible_pairs: list[tuple[tuple[int, int, int, str], ProviderAccountRecord, list[str]]] = []

    for acct in accounts:
        health_status = acct.health.health_status if acct.health is not None else "healthy"

        def _reject(code: str, detail: str) -> None:
            rejections.append(
                CandidateRejection(
                    account_id=acct.id,
                    provider=acct.provider,
                    reason_code=code,
                    detail=detail,
                )
            )
            considered.append(
                CandidateEvaluation(
                    account_id=acct.id,
                    provider=acct.provider,
                    billing_class=acct.billing_class,
                    health_status=health_status,
                    priority=acct.priority,
                    eligible=False,
                    reason_codes=[code],
                )
            )

        if acct.status != "active":
            _reject(f"account_{acct.status}", f"Account status is {acct.status}")
            continue

        if not acct.credential_present:
            _reject("credential_missing", f"Credential missing for {acct.credential_ref}")
            continue

        if request.allowed_providers is not None and acct.provider not in request.allowed_providers:
            _reject("provider_not_allowed", f"Provider {acct.provider} not in allowlist")
            continue

        if request.local_only and acct.billing_class != "local_inference":
            _reject("privacy_local_only", "Non-local provider blocked by local_only policy")
            continue

        if health_status in {"auth_error", "restricted"}:
            _reject(f"health_{health_status}", f"Account health is {health_status}")
            continue

        if acct.health is not None and acct.health.cooldown_until:
            cd_dt = _parse_iso(acct.health.cooldown_until)
            if cd_dt is not None and cd_dt > current_time:
                _reject(
                    "cooldown_active", f"Account in cooldown until {acct.health.cooldown_until}"
                )
                continue
        elif health_status == "cooldown":
            _reject("cooldown_active", "Account marked in cooldown")
            continue

        if (
            request.free_only or not request.paid_fallback_permitted
        ) and acct.billing_class == "byok":
            _reject("paid_fallback_disallowed", "Paid BYOK account disallowed by free-first policy")
            continue

        cap_ok, unknowns, cap_err = _check_capabilities(
            acct,
            request.required_capabilities,
            allow_unknown=request.allow_unknown_capabilities,
        )
        if not cap_ok and cap_err is not None:
            _reject(cap_err, f"Failed capability gate: {cap_err}")
            continue

        quota_ok, q_conf, q_err = _check_advisory_quota(
            acct,
            allow_unknown_quota=request.allow_unknown_quota,
        )
        if not quota_ok and q_err is not None:
            _reject(q_err, f"Failed advisory quota gate: {q_err}")
            continue

        billing_rank = _BILLING_RANK.get(acct.billing_class, 99) if request.prefer_free else 0
        health_rank = _HEALTH_RANK.get(health_status, 9)
        sort_key = (billing_rank, health_rank, acct.priority, acct.id)

        reasons = ["eligible"]
        if unknowns:
            reasons.append("unknown_capabilities_used")
        if q_conf is not None:
            reasons.append(f"quota_confidence:{q_conf}")

        considered.append(
            CandidateEvaluation(
                account_id=acct.id,
                provider=acct.provider,
                billing_class=acct.billing_class,
                health_status=health_status,
                priority=acct.priority,
                eligible=True,
                unknown_capabilities=unknowns,
                quota_confidence=q_conf,
                reason_codes=reasons,
            )
        )
        eligible_pairs.append((sort_key, acct, reasons))

    if not eligible_pairs:
        return RouteDecision(
            requested_model=request.requested_model,
            paid_fallback_permitted=request.paid_fallback_permitted,
            candidates_considered=considered,
            rejections=rejections,
            reason_codes=["no_eligible_candidates"],
            correlation_id=request.correlation_id,
            decided_at=now_iso,
        )

    eligible_pairs.sort(key=lambda item: item[0])
    _, winner, winner_reasons = eligible_pairs[0]

    selected_model = request.requested_model
    if (
        not explicit_prefix
        and winner.provider == "ollama"
        and request.requested_model == "router/auto"
    ):
        selected_model = "ollama:local"

    return RouteDecision(
        requested_model=request.requested_model,
        selected_account_id=winner.id,
        selected_provider=winner.provider,
        selected_model=selected_model,
        billing_class=winner.billing_class,
        paid_fallback_permitted=request.paid_fallback_permitted,
        candidates_considered=considered,
        rejections=rejections,
        reason_codes=winner_reasons,
        correlation_id=request.correlation_id,
        decided_at=now_iso,
    )


def classify_provider_failure(
    *,
    status_code: int | None = None,
    stage: Literal[
        "pre_dispatch", "upstream_response", "stream_partial", "timeout"
    ] = "upstream_response",
    error_kind: Literal["dns_resolution", "connection", "circuit_breaker_open"] | None = None,
    idempotent: bool = False,
    retry_after_seconds: int | None = None,
    now: datetime | None = None,
) -> FailureClassification:
    """Classify provider failures without falsely asserting retry safety on ambiguous outcomes."""
    current_time = now or _utc_now()
    if error_kind == "circuit_breaker_open":
        return FailureClassification(
            category="circuit_breaker_open",
            health_status="cooldown",
            retry_safe=False,
            disposition="transient",
            scope="account",
            detail=(
                "Circuit breaker is open for provider account; "
                "normal dispatch blocked until eligible."
            ),
        )
    if error_kind == "dns_resolution":
        return FailureClassification(
            category="dns_resolution_failure",
            health_status="degraded",
            retry_safe=True,
            disposition="transient",
            scope="network",
            detail="DNS resolution failed before upstream dispatch; safe to evaluate fallback.",
        )
    if error_kind == "connection":
        return FailureClassification(
            category="connection_failure",
            health_status="degraded",
            retry_safe=True,
            disposition="transient",
            scope="network",
            detail="TCP/TLS connection failed before upstream request acceptance.",
        )
    if stage == "pre_dispatch":
        return FailureClassification(
            category="local_pre_dispatch",
            health_status="healthy",
            retry_safe=True,
            disposition="transient",
            scope="account",
            detail="Failure occurred before upstream dispatch; safe to evaluate another candidate.",
        )
    if stage == "stream_partial":
        return FailureClassification(
            category="partial_stream",
            health_status="degraded",
            retry_safe=False,
            disposition="reconcile_required",
            scope="account",
            detail="Partial streamed response already emitted; transparent fallback disabled.",
        )
    if stage == "timeout":
        return FailureClassification(
            category="ambiguous_upstream_timeout",
            health_status="degraded",
            retry_safe=False,
            disposition="reconcile_required",
            scope="unknown",
            detail="Upstream execution/billing outcome is ambiguous after timeout; no auto-retry.",
        )

    if status_code == 401:
        return FailureClassification(
            category="auth_401",
            health_status="auth_error",
            retry_safe=False,
            disposition="terminal",
            scope="account",
            detail="Provider rejected account credential (401).",
        )
    if status_code == 402:
        return FailureClassification(
            category="billing_402",
            health_status="restricted",
            retry_safe=None,
            disposition="terminal",
            scope="unknown",
            detail="Provider returned 402; billing/credit cause requires explicit inspection.",
        )
    if status_code == 403:
        return FailureClassification(
            category="policy_403",
            health_status="restricted",
            retry_safe=None,
            disposition="terminal",
            scope="unknown",
            detail="Provider returned 403; account/model/policy scope is ambiguous.",
        )
    if status_code in (400, 404, 422):
        return FailureClassification(
            category="invalid_request_4xx",
            health_status="healthy",
            retry_safe=False,
            disposition="terminal",
            scope="request",
            detail=f"Client/request rejected by provider ({status_code}); terminal without retry.",
        )
    if status_code == 429:
        delay = retry_after_seconds if retry_after_seconds and retry_after_seconds > 0 else 60
        cooldown_ts = (current_time + timedelta(seconds=delay)).isoformat()
        return FailureClassification(
            category="rate_limit_429",
            health_status="cooldown",
            retry_safe=True,
            disposition="transient",
            scope="account",
            cooldown_until=cooldown_ts,
            detail=f"Rate-limited (429); scoped account cooldown applied for {delay}s.",
        )
    if status_code in (502, 503, 504):
        return FailureClassification(
            category="upstream_502_503_504",
            health_status="degraded",
            retry_safe=True if idempotent else None,
            disposition="transient" if idempotent else "reconcile_required",
            scope="network" if status_code == 502 else "unknown",
            detail=(
                f"Upstream gateway/availability error ({status_code}); "
                f"{'idempotent retry allowed' if idempotent else 'reconciliation required'}."
            ),
        )
    if status_code is not None and 500 <= status_code < 600:
        return FailureClassification(
            category="provider_5xx",
            health_status="degraded",
            retry_safe=True if idempotent else None,
            disposition="transient" if idempotent else "reconcile_required",
            scope="unknown",
            detail=f"Provider returned {status_code}; execution outcome cannot be assumed safe.",
        )
    return FailureClassification(
        category="unknown",
        health_status="degraded",
        retry_safe=None,
        disposition="reconcile_required",
        scope="unknown",
        detail="Unclassified provider failure; retry safety unknown.",
    )


def select_health_aware_fallback(
    accounts: list[ProviderAccountRecord],
    request: RoutingRequest,
    *,
    excluded_account_ids: set[str] | None = None,
    allowed_models: list[str] | None = None,
    now: datetime | None = None,
) -> RouteDecision:
    """Select an eligible health-aware free-first fallback respecting Council allowlists."""
    excluded = excluded_account_ids or set()
    if allowed_models is not None and "*" not in allowed_models:
        if request.requested_model not in allowed_models:
            return RouteDecision(
                requested_model=request.requested_model,
                paid_fallback_permitted=request.paid_fallback_permitted,
                reason_codes=["council_model_not_allowed"],
                correlation_id=request.correlation_id,
                decided_at=(now or _utc_now()).isoformat(),
            )
    filtered = [acct for acct in accounts if acct.id not in excluded]
    return select_route(request, filtered, now=now)
