"""Local OpenAI-compatible smart-routing gateway backed by OpenRouter."""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import os
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator, Literal, NamedTuple

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from src import (
    __version__,
    agent_runtime,
    alerts,
    anthropic_adapter,
    bandit,
    council_constitution,
    council_interrupt_redirect,
    council_permissions,
    custom_providers,
    db,
    harness_opt,
    master_brain,
    mcp_registry,
    meta_router,
    otel,
    provider_pool,
    quota_benchmark,
    responses_adapter,
    routes_hermes,
    routes_workspace,
    schemas,
    secret_guard,
    smoke_test,
    sync_models,
)
from src.compat import resolve_compat_header, set_dual_compat_header
from src.config import (
    BASE_DIR,
    DEFAULT_GATEWAY_API_KEY,
    ProfileConfig,
    Settings,
    ensure_gateway_api_key,
    load_env_into_environ,
    load_profiles,
    persist_env_updates,
    save_profile_update,
)
from src.installation import ensure_installation_id
from src.loop_guard import LoopGuard
from src.router import classify_auto_role

logger = logging.getLogger("orp-gateway")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

load_env_into_environ()
settings = Settings()
settings.gateway_api_key = ensure_gateway_api_key(settings.data_dir, settings.gateway_api_key)
installation_id = ensure_installation_id(settings.data_dir)
profiles: dict[str, ProfileConfig] = load_profiles(settings.profiles_path)
model_cooldown = harness_opt.ModelCooldownTracker()


def _configure_file_logging() -> None:
    """Attach a 5MB x 3 rotating file handler in the OS log directory."""
    if any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        return
    try:
        log_dir = settings.usage_log_path.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "gateway.log",
            maxBytes=5_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    except OSError:
        pass


_configure_file_logging()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage shared upstream HTTP connection pool across the gateway lifecycle."""
    logger.info(
        otel.startup_log_line(
            enabled=settings.otel_enabled,
            service_name=settings.otel_service_name,
        )
    )
    _app.state.shared_client = httpx.AsyncClient(timeout=120.0)
    try:
        db.init_db(settings.db_path)
        provider_pool.sync_provider_accounts(settings.db_path, settings)
        stale = db.prune_stale_budget_reservations(settings.db_path)
        if stale:
            logger.warning("Pruned %d stale budget reservation(s) from a previous run", stale)
        recovered = agent_runtime.recover_orphaned_runs(settings.db_path)
        if recovered:
            logger.warning("Recovered %d orphaned agent run(s) on boot", len(recovered))
        yield
    finally:
        await _app.state.shared_client.aclose()
        _app.state.shared_client = None


app = FastAPI(title="ORP Gateway Local AI Gateway", version=__version__, lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$|^tauri://localhost$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)
app.state.upstream_transport = None  # Injectable httpx.AsyncBaseTransport for hermetic tests
app.state.sync_transport = None  # Injectable httpx.BaseTransport for sync/smoke tests
app.state.context_runner = None  # Injectable subprocess runner for context tests
app.state.shared_client = None
app.state.rate_buckets = _rate_buckets
loop_guard = LoopGuard()


_RATE_LIMITED_PATHS = {"/v1/chat/completions", "/v1/messages", "/v1/responses"}
_RATE_LIMITED_PREFIX = "/api/actions/"


def _rate_limited(path: str) -> bool:
    """Return True for model-calling endpoints that consume upstream spend."""
    return path in _RATE_LIMITED_PATHS or path.startswith(_RATE_LIMITED_PREFIX)


_LOOPBACK_HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\]|::1|testserver)(:\d{1,5})?$")


@app.middleware("http")
async def _hardening_middleware(request: Request, call_next: Any) -> Response:
    """Enforce Host rebinding guard, payload size cap, RPM rate limit, and security headers."""
    started = time.monotonic()
    path = request.url.path

    host_header = (request.headers.get("host") or "").strip().lower()
    if host_header and not _LOOPBACK_HOST_RE.fullmatch(host_header):
        return JSONResponse(
            status_code=403,
            content={"detail": "Invalid Host header (loopback access only)"},
        )

    if request.method in {"POST", "PUT", "PATCH"}:
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > settings.max_request_bytes:
            return JSONResponse(
                status_code=413,
                content={"detail": "Request payload exceeds maximum allowed size"},
            )

    if _rate_limited(path) and request.method == "POST" and settings.rate_limit_rpm > 0:
        client_key = request.client.host if request.client else "local"
        now = time.monotonic()
        bucket = _rate_buckets[client_key]
        while bucket and (now - bucket[0]) >= 60.0:
            bucket.popleft()
        if len(bucket) >= settings.rate_limit_rpm:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                content={"detail": "Rate limit exceeded (RPM). Retry shortly."},
            )
        bucket.append(now)

    resp = await call_next(request)
    if path.startswith("/api/"):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Cache-Control", "no-store")
    elif path.startswith("/assets/"):
        resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    logger.info("%s %s -> %d (%dms)", request.method, path, resp.status_code, elapsed_ms)
    return resp


async def _read_json_body(request: Request) -> Any:
    """Read a JSON request body, enforcing the byte cap even without Content-Length."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > settings.max_request_bytes:
            raise HTTPException(
                status_code=413,
                detail="Request payload exceeds maximum allowed size",
            )
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc


_REQUIRED_PAYLOAD_KEYS = {"model", "messages", "stream", "stream_options", "max_tokens"}
_ESCALATION_ROLES = {"router/reasoning", "router/plan"}
_TRANSIENT_STATUS_CODES = {429, 502, 503, 504}
_UI_DIR = Path(__file__).resolve().parent / "ui"
_UI_DIST_HTML = _UI_DIR / "dist" / "index.html"
_UI_FALLBACK_HTML = _UI_DIR / "index.html"
_UI_ASSETS_DIR = _UI_DIR / "dist" / "assets"
if _UI_ASSETS_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=_UI_ASSETS_DIR), name="ui-assets")


def _is_valid_gateway_key(token: str) -> bool:
    configured = settings.gateway_api_key
    if configured == DEFAULT_GATEWAY_API_KEY and os.getenv("CVSTHRA_ALLOW_DEV_DEFAULT_KEY") != "1":
        return False
    return bool(configured) and hmac.compare_digest(token, configured)


def _is_valid_agent_key(token: str) -> bool:
    agent_key = (getattr(settings, "agent_api_key", "") or "").strip()
    if not agent_key or agent_key == DEFAULT_GATEWAY_API_KEY:
        return False
    # RR-01: Reject identical owner and agent credentials (fail closed).
    owner_key = (getattr(settings, "gateway_api_key", "") or "").strip()
    if owner_key and hmac.compare_digest(agent_key, owner_key):
        return False
    return hmac.compare_digest(token, agent_key)


class _PrincipalContext(NamedTuple):
    principal_id: str
    role: Literal["owner", "agent"]


def _authenticate_principal(
    authorization: str | None = Header(default=None),
) -> _PrincipalContext:
    """Derive trusted principal identity and role solely from the Bearer token."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    if _is_valid_gateway_key(token):
        return _PrincipalContext(principal_id="owner", role="owner")
    if _is_valid_agent_key(token):
        agent_id = (getattr(settings, "agent_api_key_identity", "agent") or "agent").strip()
        return _PrincipalContext(principal_id=agent_id or "agent", role="agent")
    raise HTTPException(status_code=401, detail="Invalid gateway API key")


def _require_owner(
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> _PrincipalContext:
    """Enforce owner-only authorization for privileged Council governance endpoints."""
    if principal.role != "owner":
        raise HTTPException(
            status_code=403,
            detail="Owner authorization required for Council governance mutation",
        )
    return principal


def _verify_auth(authorization: str | None = Header(default=None)) -> None:
    """Validate local bearer token (owner or configured agent key)."""
    _authenticate_principal(authorization)


def _verify_anthropic_or_bearer_auth(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
) -> None:
    """Validate either Anthropic x-api-key or Authorization: Bearer token."""
    token = ""
    if x_api_key:
        token = x_api_key.strip()
    elif authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing x-api-key or Bearer token")
    if not (_is_valid_gateway_key(token) or _is_valid_agent_key(token)):
        raise HTTPException(status_code=401, detail="Invalid gateway API key")


def _current_month_spend_usd() -> float:
    """Read current UTC month spend from embedded SQLite budget_state."""
    return db.get_month_spend(
        settings.db_path,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
    )


def _normalize_params(payload: dict[str, Any], profile: ProfileConfig | None) -> dict[str, Any]:
    """Strip unsupported request parameters using static per-profile allow/deny lists."""
    cleaned = dict(payload)
    cleaned.pop("metadata", None)  # Local attribution only; never forward upstream

    if profile is None:
        return cleaned

    if profile.allow_params:
        allowed = (
            set(profile.allow_params) | _REQUIRED_PAYLOAD_KEYS | {"models", "provider", "plugins"}
        )
        cleaned = {k: v for k, v in cleaned.items() if k in allowed}

    for key in profile.deny_params:
        cleaned.pop(key, None)

    return cleaned


def _apply_prompt_caching(messages: Any) -> Any:
    """Keep system messages at the top and attach ephemeral cache_control markers."""
    return harness_opt.stabilize_cache_prefix(messages)


_DEFAULT_ESTIMATE_OUTPUT_TOKENS = 4096
_DEFAULT_ESTIMATE_USD_PER_M = 5.0  # conservative ceiling when a model is not in the snapshot


def _estimate_request_cost_usd(payload: dict[str, Any]) -> tuple[float, bool]:
    """Pre-dispatch cost estimate for an atomic budget reservation.

    Uses the cached Master Brain snapshot for per-1M pricing of the primary model.
    Returns (estimated_usd, pricing_known). When pricing_known is False, the default
    estimate is a fallback heuristic only — not a guaranteed provider ceiling.
    """
    prompt_bytes = len(json.dumps(payload.get("messages") or []).encode("utf-8"))
    input_tokens = int(prompt_bytes * 1.5) + 64
    try:
        max_out = int(payload.get("max_tokens") or _DEFAULT_ESTIMATE_OUTPUT_TOKENS)
    except (TypeError, ValueError):
        max_out = _DEFAULT_ESTIMATE_OUTPUT_TOKENS
    max_out = max(1, min(max_out, _DEFAULT_ESTIMATE_OUTPUT_TOKENS))

    in_per_m = out_per_m = _DEFAULT_ESTIMATE_USD_PER_M
    pricing_known = False
    snapshot = master_brain.get_master_brain_snapshot(settings)
    if isinstance(snapshot, dict):
        entries: dict[str, dict[str, Any]] = {}
        for cat in (snapshot.get("categories") or {}).values():
            for m in (cat or {}).get("catalog") or []:
                if isinstance(m, dict) and m.get("id"):
                    entries[str(m["id"])] = m
        primary = entries.get(str(payload.get("model")))
        if primary and (
            primary.get("prompt_usd_1m") is not None or primary.get("completion_usd_1m") is not None
        ):
            in_per_m = float(primary.get("prompt_usd_1m") or 0.0)
            out_per_m = float(primary.get("completion_usd_1m") or 0.0)
            pricing_known = True
    est = (input_tokens / 1_000_000) * in_per_m + (max_out / 1_000_000) * out_per_m
    return round(est, 6), pricing_known


def _resolve_payload(body: dict[str, Any]) -> tuple[dict[str, Any], str, bool, list[str]]:
    """Map virtual router/* model names and apply OpenRouter guardrails."""
    requested_model = str(body.get("model", "")).strip()
    if not requested_model:
        raise HTTPException(status_code=400, detail="Missing 'model' field")

    profile = profiles.get(requested_model)
    payload = _normalize_params(dict(body), profile)
    is_paid = True
    fallbacks: list[str] = []

    if settings.compact_stale_tools and isinstance(payload.get("messages"), list):
        compacted, saved_chars = harness_opt.compact_stale_tool_messages(payload["messages"])
        payload["messages"] = compacted
        if saved_chars > 0:
            logger.info(
                "Harness compacted %d stale tool chars for %s", saved_chars, requested_model
            )

    if profile is not None:
        is_paid = profile.paid
        payload["model"] = profile.model
        fallbacks = list(profile.fallbacks)

        req_max = payload.get("max_tokens")
        if req_max is None or int(req_max) > profile.max_tokens:
            payload["max_tokens"] = profile.max_tokens

        if profile.prompt_caching and "messages" in payload:
            payload["messages"] = _apply_prompt_caching(payload["messages"])

        effective_fallbacks = list(profile.fallbacks)
        if requested_model == "router/free" and not effective_fallbacks:
            cached_brain = master_brain.get_master_brain_snapshot(settings)
            top_free = (
                cached_brain.get("categories", {}).get("free", {}).get("top", [])
                if isinstance(cached_brain, dict)
                else []
            )
            effective_fallbacks = [
                str(m["id"])
                for m in top_free
                if isinstance(m, dict) and m.get("id") and m["id"] != profile.model
            ][:3]

        if effective_fallbacks:
            ordered = model_cooldown.prioritize_healthy([profile.model, *effective_fallbacks])
            payload["model"] = ordered[0]
            payload["models"] = ordered[:3]
            fallbacks = ordered[1:]
            payload.setdefault("route", "fallback")

        if profile.provider:
            payload.setdefault("provider", profile.provider)

        if profile.allowed_models:
            existing_plugins = list(payload.get("plugins") or [])
            existing_plugins.append({"id": "auto-router", "allowed_models": profile.allowed_models})
            payload["plugins"] = existing_plugins
    else:
        is_paid = requested_model.startswith("custom:") or (
            not requested_model.endswith(":free") and requested_model != "openrouter/free"
        )
        if payload.get("max_tokens") is None:
            payload["max_tokens"] = 4096

    if payload.get("stream"):
        stream_opts = dict(payload.get("stream_options") or {})
        stream_opts["include_usage"] = True
        payload["stream_options"] = stream_opts

    return payload, requested_model, is_paid, fallbacks


def _extract_tags(request: Request, body: dict[str, Any]) -> dict[str, str | None]:
    """Extract FinOps attribution tags from headers or optional payload metadata."""
    meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    return {
        "session_id": resolve_compat_header(
            request.headers, "x-cvsthra-session-id", "x-orp-session-id"
        )
        or meta.get("session_id"),
        "task_id": resolve_compat_header(request.headers, "x-cvsthra-task-id", "x-orp-task-id")
        or meta.get("task_id"),
        "repo": resolve_compat_header(request.headers, "x-cvsthra-repo", "x-orp-repo")
        or meta.get("repo"),
        "mode": resolve_compat_header(request.headers, "x-cvsthra-mode", "x-orp-mode")
        or meta.get("mode"),
    }


def _openrouter_headers() -> dict[str, str]:
    """Build headers for upstream OpenRouter requests."""
    if not settings.openrouter_api_key or settings.openrouter_api_key.startswith(
        "sk-or-v1-replace"
    ):
        raise HTTPException(status_code=500, detail="OPENROUTER_API_KEY is not configured in .env")
    return {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": settings.openrouter_site_url,
        "X-Title": settings.openrouter_app_name,
    }


@asynccontextmanager
async def _upstream_client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield shared pooled AsyncClient in production, or isolated mock client in tests."""
    if app.state.upstream_transport is not None:
        async with httpx.AsyncClient(
            timeout=120.0,
            follow_redirects=False,
            transport=app.state.upstream_transport,
        ) as c:
            yield c
        return
    shared = getattr(app.state, "shared_client", None)
    if shared is not None and not shared.is_closed:
        yield shared
        return
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=False) as c:
        yield c


def _safe_json_error(resp: httpx.Response) -> dict[str, Any]:
    """Parse upstream error JSON safely without crashing on HTML/text error pages."""
    try:
        parsed = resp.json()
        out = parsed if isinstance(parsed, dict) else {"error": {"message": str(parsed)}}
    except ValueError:
        out = {"error": {"message": resp.text[:500] or f"Upstream HTTP {resp.status_code}"}}
    if resp.status_code == 404 and "data policy" in json.dumps(out).lower():
        out["orp_hint"] = (
            "OpenRouter :free models often require enabling prompt logging/training in "
            "https://openrouter.ai/settings/privacy — or switch to router/coding / a paid route."
        )
    return out


def _extract_cached_tokens(usage: dict[str, Any]) -> int:
    """Extract cached_tokens separately for cache-aware FinOps accounting."""
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        return int(details["cached_tokens"] or 0)
    return int(usage.get("cached_tokens", 0) or 0)


def _record_usage(
    *,
    requested_model: str,
    primary_model: str,
    actual_model: str,
    provider: str | None,
    usage: dict[str, Any] | None,
    latency_ms: int,
    status: int,
    tags: dict[str, str | None],
    generation_id: str | None = None,
    cost_status: str = "known",
) -> None:
    """Persist metadata-only FinOps telemetry in SQLite."""
    usage = usage or {}
    prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
    completion_tokens = int(usage.get("completion_tokens", 0) or 0)
    cached_tokens = _extract_cached_tokens(usage)
    raw_cost = usage.get("cost") if usage.get("cost") is not None else usage.get("total_cost", 0.0)
    cost_usd = float(raw_cost or 0.0)

    if prompt_tokens > 32000:
        logger.warning(
            "High context alert (%d prompt_tokens) on %s — consider starting a fresh task.",
            prompt_tokens,
            requested_model,
        )

    resolved_provider = provider or (
        actual_model.split("/", 1)[0] if "/" in actual_model else "openrouter"
    )
    fallback_used = actual_model != primary_model

    db.record_request(
        settings.db_path,
        role=requested_model,
        model=actual_model,
        provider=resolved_provider,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        status=status,
        fallback_used=fallback_used,
        session_id=tags.get("session_id"),
        task_id=tags.get("task_id"),
        repo=tags.get("repo"),
        mode=tags.get("mode"),
        generation_id=generation_id,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
        cost_status=cost_status,
    )


@app.get("/", response_class=HTMLResponse)
def web_ui() -> HTMLResponse:
    """Serve the embedded local Web UI dashboard and chat playground."""
    ui_file = _UI_DIST_HTML if _UI_DIST_HTML.exists() else _UI_FALLBACK_HTML
    if not ui_file.exists():
        raise HTTPException(status_code=404, detail="UI bundle not found")
    security_headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'"
        ),
    }
    return HTMLResponse(
        content=ui_file.read_text(encoding="utf-8"),
        headers=security_headers,
    )


@app.get("/favicon.svg")
def web_favicon() -> Response:
    """Serve the custom ORP Gateway SVG favicon."""
    fav = _UI_DIR / "dist" / "favicon.svg"
    if not fav.exists():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return Response(content=fav.read_bytes(), media_type="image/svg+xml")


@app.get("/health", response_model=schemas.HealthResponse)
def health() -> dict[str, Any]:
    """Health check and current monthly spend summary."""
    spend = _current_month_spend_usd()
    return {
        "status": "ok",
        "profiles_loaded": len(profiles),
        "month_spend_usd": spend,
        "soft_alert_usd": settings.soft_alert_usd,
        "monthly_cap_usd": settings.monthly_cap_usd,
    }


@app.get(
    "/api/local-session",
    response_model=schemas.LocalSessionResponse,
    response_model_exclude_none=True,
)
def api_local_session(request: Request) -> dict[str, Any]:
    """Auto-provide GATEWAY_API_KEY only to same-origin loopback Web UI requests."""
    sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch and sec_fetch not in {"same-origin", "same-site", "none"}:
        raise HTTPException(status_code=403, detail="Cross-site local-session access denied")

    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(status_code=403, detail="Loopback access only")

    key = settings.gateway_api_key.strip()
    if not key or key == "local-dev-key-change-me":
        return {"auto_connect": False}
    return {"auto_connect": True, "gateway_api_key": key}


@app.get(
    "/api/spend", response_model=schemas.SpendSummaryResponse, dependencies=[Depends(_verify_auth)]
)
def api_spend(month: str | None = None, live: bool = False) -> dict[str, Any]:
    """Return FinOps spend summary from SQLite and optional live OpenRouter balance."""
    summary = db.get_spend_summary(
        settings.db_path,
        month=month,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
    )
    if live:
        summary["openrouter_key"] = alerts.fetch_openrouter_key_info(
            settings,
            transport=app.state.sync_transport,
        )
    return summary


@app.post(
    "/api/actions/test-telegram",
    response_model=schemas.ActionResultResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_test_telegram() -> dict[str, Any]:
    """Send a one-way test alert via configured Telegram bot."""
    ok, detail = alerts.send_telegram_message(
        settings,
        "ORP Gateway test alert: Telegram billing & loop notifications are active.",
        transport=app.state.sync_transport,
    )
    return {"ok": ok, "detail": detail}


@app.get("/api/events", response_model=schemas.EventsResponse, dependencies=[Depends(_verify_auth)])
def api_events(limit: int = 50) -> dict[str, Any]:
    """Return recent metadata-only requests, loop_events, smoke_runs, and snapshots."""
    return db.get_recent_events(settings.db_path, limit=max(1, min(limit, 200)))


@app.get(
    "/api/profiles", response_model=schemas.ProfilesResponse, dependencies=[Depends(_verify_auth)]
)
def api_profiles() -> dict[str, Any]:
    """Return active virtual routing profiles."""
    return {"profiles": {name: cfg.model_dump() for name, cfg in profiles.items()}}


@app.post(
    "/api/profiles/auto-pick",
    response_model=schemas.ActionResultResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_auto_pick_profiles() -> dict[str, Any]:
    """Update router/coding, router/plan, and router/fast from Master Brain Top-5 picks."""
    snap = master_brain.get_master_brain_snapshot(settings)
    cats = snap.get("categories") or {}
    code_top = (cats.get("code") or {}).get("top") or []
    free_top = (cats.get("free") or {}).get("top") or []

    updated_roles: list[str] = []
    if code_top and "router/coding" in profiles:
        coding_primary = str(code_top[0]["id"])
        coding_fbs = [str(m["id"]) for m in code_top[1:3] if m.get("id")]
        reloaded = save_profile_update(
            "router/coding",
            model=coding_primary,
            fallbacks=coding_fbs or None,
            path=settings.profiles_path,
        )
        profiles.clear()
        profiles.update(reloaded)
        updated_roles.append("router/coding")

    reasoning_cands = [
        m
        for m in code_top
        if m.get("level") in {"reasoning", "architect"}
        or "reasoning" in (m.get("supported_parameters") or [])
    ]
    plan_pool = reasoning_cands or code_top
    if plan_pool and "router/plan" in profiles:
        plan_primary = str(plan_pool[0]["id"])
        plan_fbs = [str(m["id"]) for m in plan_pool[1:3] if m.get("id")]
        reloaded = save_profile_update(
            "router/plan",
            model=plan_primary,
            fallbacks=plan_fbs or None,
            path=settings.profiles_path,
        )
        profiles.clear()
        profiles.update(reloaded)
        updated_roles.append("router/plan")

    if free_top and "router/fast" in profiles:
        reloaded = save_profile_update(
            "router/fast",
            model=str(free_top[0]["id"]),
            path=settings.profiles_path,
        )
        profiles.clear()
        profiles.update(reloaded)
        updated_roles.append("router/fast")

    return {
        "updated": updated_roles,
        "profiles": {name: cfg.model_dump() for name, cfg in profiles.items()},
    }


@app.put(
    "/api/profiles/{role:path}",
    response_model=schemas.ProfileUpdateResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_update_profile(role: str, request: Request) -> dict[str, Any]:
    """Update a virtual profile in profiles.yaml and reload live without restarting."""
    body = await _read_json_body(request)
    raw_fb = body.get("fallbacks")
    fallbacks: list[str] | None = None
    if raw_fb is not None:
        fallbacks = (
            [str(f) for f in raw_fb]
            if isinstance(raw_fb, list)
            else [s.strip() for s in str(raw_fb).split(",") if s.strip()]
        )
    max_tok: int | None = None
    if "max_tokens" in body and body["max_tokens"] is not None:
        try:
            max_tok = int(body["max_tokens"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid max_tokens") from exc

    caching: bool | None = bool(body["prompt_caching"]) if "prompt_caching" in body else None
    model_val = (
        str(body["model"]).strip() if "model" in body and body["model"] is not None else None
    )

    try:
        reloaded = save_profile_update(
            role,
            model=model_val,
            fallbacks=fallbacks,
            max_tokens=max_tok,
            prompt_caching=caching,
            path=settings.profiles_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    profiles.clear()
    profiles.update(reloaded)
    return {
        "profile": profiles[role].model_dump(),
        "profiles": {name: cfg.model_dump() for name, cfg in profiles.items()},
    }


@app.get("/api/bandit", response_model=schemas.BanditResponse, dependencies=[Depends(_verify_auth)])
def api_bandit() -> dict[str, Any]:
    """Return UCB1 outcome-feedback rankings for each configured profile."""
    rankings = {}
    for name, cfg in profiles.items():
        candidates = [cfg.model, *cfg.fallbacks]
        rankings[name] = bandit.rank_profile_models(settings.db_path, name, candidates)
    return {"rankings": rankings}


@app.get(
    "/api/free-models",
    response_model=schemas.FreeModelsResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_free_models(refresh: bool = False) -> dict[str, Any]:
    """List $0 / :free OpenRouter models (for chat & low-risk testing only)."""
    models = sync_models.list_free_models(
        settings,
        refresh=refresh,
        transport=app.state.sync_transport,
    )
    return {"models": models}


@app.get("/api/doctor", response_model=schemas.DoctorResponse, dependencies=[Depends(_verify_auth)])
def api_doctor(network: bool = False) -> dict[str, Any]:
    """Run safe local environment diagnostics for the Web UI."""
    import sys

    env_file = BASE_DIR / ".env"
    key_set = bool(
        settings.openrouter_api_key
        and not settings.openrouter_api_key.startswith("sk-or-v1-replace")
    )
    checks = [
        {
            "name": "python>=3.11",
            "ok": sys.version_info >= (3, 11),
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        },
        {"name": "env_file_present", "ok": env_file.exists(), "detail": str(env_file)},
        {
            "name": "openrouter_key_set",
            "ok": key_set,
            "detail": "configured" if key_set else "missing/placeholder",
        },
        {
            "name": "data_dir_writable",
            "ok": settings.data_dir.exists(),
            "detail": str(settings.data_dir),
        },
        {
            "name": "db_path",
            "ok": True,
            "detail": str(settings.db_path),
        },
    ]
    if network:
        try:
            with httpx.Client(timeout=5.0, transport=app.state.sync_transport) as client:
                resp = client.get(f"{settings.openrouter_base_url.rstrip('/')}/models")
            checks.append(
                {
                    "name": "openrouter_reachable",
                    "ok": resp.status_code == 200,
                    "detail": f"HTTP {resp.status_code}",
                }
            )
        except httpx.HTTPError as exc:
            checks.append({"name": "openrouter_reachable", "ok": False, "detail": str(exc)})
    return {"checks": checks}


@app.post(
    "/api/actions/sync-models",
    response_model=schemas.ActionResultResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_sync_models() -> dict[str, Any]:
    """Trigger OpenRouter catalog discovery and diff report from the Web UI."""
    diff = sync_models.sync_models(
        settings,
        apply=False,
        transport=app.state.sync_transport,
    )
    return diff


@app.post(
    "/api/actions/smoke-test",
    response_model=schemas.ActionResultResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_smoke_test(request: Request) -> dict[str, Any]:
    """Run the 4-case smoke-test promotion gate for a candidate model."""
    body = await _read_json_body(request)
    model_id = str(body.get("model", "")).strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="Missing 'model' field")
    return smoke_test.run_smoke_test(
        model_id,
        settings,
        transport=app.state.sync_transport,
    )


@app.get(
    "/api/quota/intelligence",
    dependencies=[Depends(_verify_auth)],
)
def api_quota_intelligence(warn_days: int = 7) -> dict[str, Any]:
    """Return promo credit expiry alerts and quota burn-rate/exhaustion forecasts."""
    bounded_days = max(1, min(int(warn_days), 90))
    return quota_benchmark.get_quota_intelligence_summary(
        settings.db_path, warn_within_days=bounded_days
    ).model_dump()


@app.get(
    "/api/benchmarks",
    dependencies=[Depends(_verify_auth)],
)
def api_list_benchmarks(
    model_id: str | None = None,
    suite_name: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return Model Benchmark Lab run history and aggregated leaderboard."""
    runs = quota_benchmark.list_benchmark_runs(
        settings.db_path, model_id=model_id, suite_name=suite_name, limit=limit
    )
    leaderboard = quota_benchmark.compare_benchmark_leaderboard(
        settings.db_path, suite_name=suite_name
    )
    return {
        "runs": [r.model_dump() for r in runs],
        "leaderboard": [e.model_dump() for e in leaderboard],
    }


@app.post(
    "/api/actions/benchmark",
    dependencies=[Depends(_verify_auth)],
)
async def api_run_benchmark(request: Request) -> dict[str, Any]:
    """Execute the deterministic Model Benchmark Lab suite and persist results."""
    body = await _read_json_body(request)
    model_id = str(body.get("model_id") or body.get("model") or "").strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="Missing 'model_id' field")
    suite_name = str(body.get("suite_name") or "core-v1").strip() or "core-v1"
    account_id = body.get("provider_account_id")
    allow_paid = bool(body.get("allow_paid", False))
    try:
        return quota_benchmark.run_benchmark_suite(
            model_id,
            settings,
            provider_account_id=str(account_id) if account_id else None,
            suite_name=suite_name,
            transport=app.state.sync_transport,
            allow_paid=allow_paid,
        ).model_dump()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.get("/api/runtime/tasks")
def api_list_runtime_tasks(
    status: agent_runtime.TaskStatus | None = None,
    limit: int = 50,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """List local AgentTask records (scoped to principal when caller is an agent)."""
    tasks = agent_runtime.list_tasks(settings.db_path, status=status, limit=limit)
    if principal.role == "agent":
        tasks = [t for t in tasks if t.assigned_agent == principal.principal_id]
    return {"tasks": [t.model_dump() for t in tasks]}


@app.post("/api/runtime/tasks")
async def api_create_runtime_task(
    request: Request,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Create a local AgentTask idempotently with explicit workspace policy."""
    body = await _read_json_body(request)
    objective = str(body.get("objective") or "").strip()
    workspace_root = str(body.get("workspace_root") or "").strip()
    if not objective or not workspace_root:
        raise HTTPException(status_code=400, detail="Missing 'objective' or 'workspace_root'")
    requested_agent = str(body.get("assigned_agent") or "local-agent")
    if principal.role == "agent":
        if "assigned_agent" in body and requested_agent != principal.principal_id:
            raise HTTPException(
                status_code=403,
                detail="Agent cannot create tasks for another agent identity",
            )
        requested_agent = principal.principal_id
    try:
        policy = agent_runtime.RuntimePolicy(
            workspace_root=workspace_root,
            max_runtime_seconds=int(body.get("max_runtime_seconds", 600)),
            max_events=int(body.get("max_events", 500)),
            allow_network=bool(body.get("allow_network", False)),
            require_approval_for_writes=bool(body.get("require_approval_for_writes", True)),
            local_only=bool(body.get("local_only", True)),
        )
        task = agent_runtime.create_task(
            settings.db_path,
            workspace_id=str(body.get("workspace_id") or "default"),
            objective=objective,
            policy=policy,
            assigned_agent=requested_agent,
            assigned_model=str(body.get("assigned_model") or "openrouter/free"),
            idempotency_key=(
                str(body.get("idempotency_key")) if body.get("idempotency_key") else None
            ),
            budget_limit_usd=float(body.get("budget_limit_usd", 0.0)),
        )
        return task.model_dump()
    except agent_runtime.RuntimeSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/runtime/tasks/{task_id}")
def api_get_runtime_task(
    task_id: str,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Fetch a single AgentTask by ID (cross-agent access denied)."""
    task = agent_runtime.get_task(settings.db_path, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if principal.role == "agent" and task.assigned_agent != principal.principal_id:
        raise HTTPException(status_code=403, detail="Cross-agent task access denied")
    return task.model_dump()


@app.post("/api/runtime/tasks/{task_id}/cancel")
async def api_cancel_runtime_task(
    task_id: str,
    request: Request,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Cancel an AgentTask and any owned running processes."""
    body = await _read_json_body(request)
    reason = str(body.get("reason") or "cancelled_via_api")
    existing = agent_runtime.get_task(settings.db_path, task_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Unknown task_id: {task_id}")
    if principal.role == "agent" and existing.assigned_agent != principal.principal_id:
        raise HTTPException(status_code=403, detail="Cross-agent task cancellation denied")
    try:
        task = agent_runtime.cancel_task_and_runs(settings.db_path, task_id, reason=reason)
        return task.model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/runtime/tasks/{task_id}/events")
def api_list_runtime_events(
    task_id: str,
    after_cursor: int = 0,
    limit: int = 100,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Replay bounded AgentEvent stream for task_id after cursor_id."""
    task = agent_runtime.get_task(settings.db_path, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if principal.role == "agent" and task.assigned_agent != principal.principal_id:
        raise HTTPException(status_code=403, detail="Cross-agent task events access denied")
    events = agent_runtime.list_task_events(
        settings.db_path, task_id, after_cursor=after_cursor, limit=limit
    )
    return {"events": [e.model_dump() for e in events]}


@app.post("/api/runtime/approvals/{approval_id}/decide")
async def api_decide_runtime_approval(
    approval_id: str,
    request: Request,
    principal: _PrincipalContext = Depends(_require_owner),
) -> dict[str, Any]:
    """Approve or deny a pending AgentApproval gate (owner-only)."""
    body = await _read_json_body(request)
    decision = str(body.get("decision") or "").strip()
    if decision not in ("approved", "denied"):
        raise HTTPException(status_code=400, detail="Decision must be 'approved' or 'denied'")
    try:
        apr = agent_runtime.decide_approval(
            settings.db_path,
            approval_id,
            decision=decision,  # type: ignore[arg-type]
            decided_by=principal.principal_id,
            note=str(body.get("note")) if body.get("note") else None,
        )
        return apr.model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except agent_runtime.InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/budget", response_model=schemas.BudgetResponse, dependencies=[Depends(_verify_auth)])
def api_get_budget() -> dict[str, Any]:
    """Return active monthly budget caps and current spend."""
    return db.get_spend_summary(
        settings.db_path,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
    )


@app.put("/api/budget", response_model=schemas.BudgetResponse, dependencies=[Depends(_verify_auth)])
async def api_update_budget(request: Request) -> dict[str, Any]:
    """Adjust monthly soft/hard budget caps live without resetting spend."""
    body = await _read_json_body(request)
    try:
        soft = round(float(body.get("soft_alert_usd", settings.soft_alert_usd)), 2)
        cap = round(float(body.get("hard_cap_usd", settings.monthly_cap_usd)), 2)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Budget caps must be valid numbers") from exc

    if soft <= 0 or cap <= 0 or soft > cap or cap > 10000.0:
        raise HTTPException(
            status_code=400,
            detail="Require 0 < soft_alert_usd <= hard_cap_usd <= 10000.0",
        )

    settings.soft_alert_usd = soft
    settings.monthly_cap_usd = cap
    env_target = getattr(app.state, "env_path", None)
    if env_target is not False:
        persist_env_updates(
            {"SOFT_ALERT_USD": f"{soft:.2f}", "MONTHLY_CAP_USD": f"{cap:.2f}"},
            env_path=env_target,
        )
    updated = db.update_budget_limits(
        settings.db_path,
        soft_alert_usd=soft,
        hard_cap_usd=cap,
    )
    warning: str | None = None
    if body.get("check_openrouter"):
        try:
            key_info = alerts.fetch_openrouter_key_info(
                settings,
                transport=app.state.sync_transport,
            )
            or_limit = key_info.get("limit")
            if or_limit is not None and float(or_limit) < cap:
                warning = (
                    f"OpenRouter key limit (${float(or_limit):.2f}) is lower than "
                    f"your gateway cap (${cap:.2f})."
                )
            elif or_limit is None:
                warning = (
                    "OpenRouter key has no upstream limit set—consider setting one on "
                    "openrouter.ai."
                )
        except Exception:
            warning = None

    return {**updated, "warning": warning}


def _masked_key_hint(val: str) -> str:
    clean = val.strip()
    if not clean or clean.startswith("sk-or-v1-replace"):
        return ""
    if len(clean) <= 10:
        return "••••"
    return f"{clean[:8]}••••{clean[-4:]}"


def _settings_snapshot() -> dict[str, Any]:
    or_hint = _masked_key_hint(settings.openrouter_api_key)
    tg_set = bool(settings.telegram_bot_token.strip() and settings.telegram_chat_id.strip())
    return {
        "usd_inr_rate": settings.usd_inr_rate,
        "soft_alert_usd": settings.soft_alert_usd,
        "monthly_cap_usd": settings.monthly_cap_usd,
        "ledger_retention_days": settings.ledger_retention_days,
        "max_chat_sessions": settings.max_chat_sessions,
        "max_messages_per_chat": settings.max_messages_per_chat,
        "rate_limit_rpm": settings.rate_limit_rpm,
        "redact_outbound_secrets": settings.redact_outbound_secrets,
        "compact_stale_tools": settings.compact_stale_tools,
        "ollama_base_url": settings.ollama_base_url,
        "ollama_fallback_model": settings.ollama_fallback_model,
        "openrouter_key_set": bool(or_hint),
        "openrouter_key_hint": or_hint,
        "telegram_configured": tg_set,
        "telegram_chat_id": settings.telegram_chat_id,
    }


@app.get(
    "/api/settings", response_model=schemas.SettingsResponse, dependencies=[Depends(_verify_auth)]
)
def api_get_settings() -> dict[str, Any]:
    """Return non-secret gateway defaults and masked integration status."""
    return _settings_snapshot()


@app.put(
    "/api/settings", response_model=schemas.SettingsResponse, dependencies=[Depends(_verify_auth)]
)
async def api_update_settings(request: Request) -> dict[str, Any]:
    """Validate and apply gateway defaults and write-only keys without restart."""
    body = await _read_json_body(request)
    try:
        usd_inr = round(float(body.get("usd_inr_rate", settings.usd_inr_rate)), 4)
        soft = round(float(body.get("soft_alert_usd", settings.soft_alert_usd)), 2)
        cap = round(float(body.get("monthly_cap_usd", settings.monthly_cap_usd)), 2)
        retention = int(body.get("ledger_retention_days", settings.ledger_retention_days))
        max_chats = int(body.get("max_chat_sessions", settings.max_chat_sessions))
        max_msgs = int(body.get("max_messages_per_chat", settings.max_messages_per_chat))
        rpm = int(body.get("rate_limit_rpm", settings.rate_limit_rpm))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid numeric setting value") from exc

    if usd_inr <= 0 or usd_inr > 10000:
        raise HTTPException(status_code=400, detail="usd_inr_rate must be in (0, 10000]")
    if soft <= 0 or cap <= 0 or soft > cap or cap > 10000.0:
        raise HTTPException(
            status_code=400, detail="Require 0 < soft_alert_usd <= monthly_cap_usd <= 10000"
        )
    if not (1 <= retention <= 365):
        raise HTTPException(status_code=400, detail="ledger_retention_days must be 1..365")
    if not (1 <= max_chats <= 200):
        raise HTTPException(status_code=400, detail="max_chat_sessions must be 1..200")
    if not (10 <= max_msgs <= 500):
        raise HTTPException(status_code=400, detail="max_messages_per_chat must be 10..500")
    if not (0 <= rpm <= 6000):
        raise HTTPException(status_code=400, detail="rate_limit_rpm must be 0..6000")

    redact = bool(body.get("redact_outbound_secrets", settings.redact_outbound_secrets))
    compact_tools = bool(body.get("compact_stale_tools", settings.compact_stale_tools))
    env_updates: dict[str, str] = {
        "USD_INR_RATE": str(usd_inr),
        "SOFT_ALERT_USD": f"{soft:.2f}",
        "MONTHLY_CAP_USD": f"{cap:.2f}",
        "LEDGER_RETENTION_DAYS": str(retention),
        "MAX_CHAT_SESSIONS": str(max_chats),
        "MAX_MESSAGES_PER_CHAT": str(max_msgs),
        "RATE_LIMIT_RPM": str(rpm),
        "REDACT_OUTBOUND_SECRETS": "true" if redact else "false",
        "COMPACT_STALE_TOOLS": "true" if compact_tools else "false",
    }

    settings.usd_inr_rate = usd_inr
    settings.soft_alert_usd = soft
    settings.monthly_cap_usd = cap
    settings.ledger_retention_days = retention
    settings.max_chat_sessions = max_chats
    settings.max_messages_per_chat = max_msgs
    settings.rate_limit_rpm = rpm
    settings.redact_outbound_secrets = redact
    settings.compact_stale_tools = compact_tools

    if "ollama_base_url" in body:
        ollama_url = str(body.get("ollama_base_url") or "").strip().rstrip("/")
        settings.ollama_base_url = ollama_url
        env_updates["OLLAMA_BASE_URL"] = ollama_url

    if "ollama_fallback_model" in body:
        ollama_model = str(body.get("ollama_fallback_model") or "").strip() or "qwen2.5-coder:7b"
        settings.ollama_fallback_model = ollama_model
        env_updates["OLLAMA_FALLBACK_MODEL"] = ollama_model

    new_or_key = str(body.get("openrouter_api_key") or "").strip()
    if new_or_key:
        settings.openrouter_api_key = new_or_key
        env_updates["OPENROUTER_API_KEY"] = new_or_key

    new_tg_token = str(body.get("telegram_bot_token") or "").strip()
    if new_tg_token:
        settings.telegram_bot_token = new_tg_token
        env_updates["TELEGRAM_BOT_TOKEN"] = new_tg_token

    if "telegram_chat_id" in body:
        chat_id = str(body.get("telegram_chat_id") or "").strip()
        settings.telegram_chat_id = chat_id
        env_updates["TELEGRAM_CHAT_ID"] = chat_id

    env_target = getattr(app.state, "env_path", None)
    if env_target is not False:
        persist_env_updates(env_updates, env_path=env_target)

    db.update_budget_limits(settings.db_path, soft_alert_usd=soft, hard_cap_usd=cap)
    return _settings_snapshot()


@app.get(
    "/api/providers",
    response_model=schemas.ProvidersListResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_list_providers() -> dict[str, Any]:
    """List custom OpenAI/Anthropic-compatible AI providers (keys masked)."""
    return {"providers": custom_providers.list_providers(settings)}


@app.post(
    "/api/providers",
    response_model=schemas.ProviderMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_upsert_provider(request: Request) -> dict[str, Any]:
    """Add or update a custom AI provider; write-only API key persists to .env."""
    body = await _read_json_body(request)
    raw_models = body.get("models")
    models = (
        [str(m) for m in raw_models]
        if isinstance(raw_models, list)
        else [s.strip() for s in str(raw_models or "").split(",") if s.strip()]
    )
    try:
        provider = custom_providers.upsert_provider(
            settings,
            provider_id=str(body.get("id") or ""),
            name=str(body.get("name") or ""),
            base_url=str(body.get("base_url") or ""),
            api_format=str(body.get("api_format") or "openai"),
            models=models,
            api_key=str(body.get("api_key") or ""),
            env_path=getattr(app.state, "env_path", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"provider": provider, "providers": custom_providers.list_providers(settings)}


@app.delete(
    "/api/providers/{provider_id}",
    response_model=schemas.ProviderMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_delete_provider(provider_id: str) -> dict[str, Any]:
    """Remove a custom AI provider from the local registry."""
    deleted = custom_providers.delete_provider(settings, provider_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Provider not found")
    return {"deleted": True, "providers": custom_providers.list_providers(settings)}


@app.get(
    "/api/provider-accounts",
    response_model=schemas.ProviderAccountsResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_list_provider_accounts() -> dict[str, Any]:
    """Return normalized provider accounts with tri-state capabilities and masked credentials."""
    accounts = [
        a.model_dump() for a in provider_pool.list_provider_accounts_sanitized(settings.db_path)
    ]
    return {"accounts": accounts}


@app.post(
    "/api/provider-accounts/sync",
    response_model=schemas.ProviderAccountsSyncResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_sync_provider_accounts() -> dict[str, Any]:
    """Idempotently synchronize provider accounts from env and providers.json."""
    res = provider_pool.sync_provider_accounts(settings.db_path, settings)
    accounts = [
        a.model_dump() for a in provider_pool.list_provider_accounts_sanitized(settings.db_path)
    ]
    return {"synced": res["synced"], "accounts": accounts}


@app.post(
    "/api/meta-router/select",
    response_model=schemas.RouteDecisionResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_meta_router_select(request: Request) -> dict[str, Any]:
    """Read-only dry-run route selection preview (never reserves budget or resolves secrets)."""
    body = await _read_json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON object expected")
    try:
        routing_req = meta_router.RoutingRequest(**body)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid routing request: {exc}") from exc
    accounts = provider_pool.list_provider_accounts_sanitized(settings.db_path)
    decision = meta_router.select_route(routing_req, accounts)
    return decision.model_dump()


@app.get(
    "/api/mcp-servers",
    response_model=schemas.McpServersListResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_list_mcp_servers() -> dict[str, Any]:
    """List configured custom MCP servers and estimated per-turn schema token overhead."""
    return mcp_registry.list_mcp_servers(settings)


@app.post(
    "/api/mcp-servers",
    response_model=schemas.McpServerMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_upsert_mcp_server(request: Request) -> dict[str, Any]:
    """Add an MCP server via form fields or standard mcpServers JSON import."""
    body = await _read_json_body(request)
    raw_json = str(body.get("mcp_json") or "").strip()
    try:
        if raw_json:
            return mcp_registry.import_mcp_servers_json(settings, raw_json)
        raw_args = body.get("args")
        args = (
            [str(a) for a in raw_args]
            if isinstance(raw_args, list)
            else str(raw_args or "").split()
        )
        return mcp_registry.upsert_mcp_server(
            settings,
            server_id=str(body.get("id") or ""),
            command=str(body.get("command") or ""),
            args=args,
            url=str(body.get("url") or ""),
            enabled=bool(body.get("enabled", True)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch(
    "/api/mcp-servers/{server_id}",
    response_model=schemas.McpServerMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_toggle_mcp_server(server_id: str, request: Request) -> dict[str, Any]:
    """Enable or disable a configured MCP server."""
    body = await _read_json_body(request)
    try:
        return mcp_registry.toggle_mcp_server(
            settings, server_id, enabled=bool(body.get("enabled", True))
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post(
    "/api/mcp-servers/{server_id}/inspect",
    response_model=schemas.McpServerMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_inspect_mcp_server(server_id: str) -> dict[str, Any]:
    """Inspect tools/list on an MCP server and calculate FinOps schema token overhead."""
    runner = getattr(app.state, "mcp_stdio_runner", None)
    kwargs: dict[str, Any] = {"http_transport": app.state.sync_transport}
    if runner is not None:
        kwargs["stdio_runner"] = runner
    try:
        return mcp_registry.inspect_mcp_server(settings, server_id, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"MCP inspect failed: {exc}") from exc


@app.delete(
    "/api/mcp-servers/{server_id}",
    response_model=schemas.McpServerMutationResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_delete_mcp_server(server_id: str) -> dict[str, Any]:
    """Delete a configured MCP server."""
    deleted = mcp_registry.delete_mcp_server(settings, server_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="MCP server not found")
    return mcp_registry.list_mcp_servers(settings)


@app.get(
    "/api/analytics/daily",
    response_model=schemas.AnalyticsDailyResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_daily_analytics(days: int = 14) -> dict[str, Any]:
    """Return daily spend, token, cache, and reliability rollups."""
    clamped = max(1, min(days, 90))
    return {"days": db.get_daily_analytics(settings.db_path, days=clamped)}


@app.get(
    "/api/analytics/insights",
    response_model=schemas.AnalyticsInsightsResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_analytics_insights(days: int = 30) -> dict[str, Any]:
    """Return burn-rate projection, model latency/error reliability, and mode breakdown."""
    clamped = max(1, min(days, 90))
    return db.get_finops_insights(
        settings.db_path,
        hard_cap_usd=settings.monthly_cap_usd,
        days=clamped,
    )


@app.get("/api/ledger", response_model=schemas.LedgerResponse, dependencies=[Depends(_verify_auth)])
def api_get_ledger(
    limit: int = 100,
    offset: int = 0,
    days: int = 60,
    role: str | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    """Return paginated per-request FinOps ledger with INR conversion rate."""
    data = db.get_request_ledger(
        settings.db_path,
        limit=limit,
        offset=offset,
        days=days,
        role=role,
        search=search,
    )
    return {**data, "usd_inr_rate": settings.usd_inr_rate, "retention_days": days}


@app.get("/api/ledger/export", dependencies=[Depends(_verify_auth)])
def api_export_ledger(format: str = "csv", days: int = 60) -> Response:
    """Export per-request FinOps ledger as CSV or JSON."""
    rows = db.export_request_ledger(settings.db_path, days=days)
    if format.lower() == "json":
        return Response(
            content=json.dumps({"days": days, "items": rows}, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="orp-spend-ledger.json"'},
        )
    buf = io.StringIO()
    fieldnames = [
        "id",
        "timestamp",
        "generation_id",
        "role",
        "model",
        "provider",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "cost_usd",
        "latency_ms",
        "status",
        "fallback_used",
        "session_id",
        "task_id",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="orp-spend-ledger.csv"'},
    )


@app.delete(
    "/api/ledger", response_model=schemas.LedgerDeleteResponse, dependencies=[Depends(_verify_auth)]
)
async def api_delete_ledger(request: Request) -> dict[str, Any]:
    """Delete selected ledger rows or prune entries older than N days."""
    ids: list[int] | None = None
    older_than_days: int | None = None
    raw_body = await request.body()
    if raw_body:
        body = json.loads(raw_body.decode("utf-8"))
        if isinstance(body.get("ids"), list):
            ids = [int(i) for i in body["ids"]]
        if body.get("older_than_days") is not None:
            older_than_days = int(body["older_than_days"])
    elif request.query_params.get("older_than_days") is not None:
        older_than_days = int(request.query_params["older_than_days"])
    deleted = db.delete_request_rows(
        settings.db_path,
        ids=ids,
        older_than_days=older_than_days,
    )
    return {"deleted": deleted}


@app.get(
    "/api/chats", response_model=schemas.ChatsListResponse, dependencies=[Depends(_verify_auth)]
)
def api_list_chats() -> dict[str, Any]:
    """List bounded local chat sessions."""
    return {
        "max_sessions": settings.max_chat_sessions,
        "chats": db.list_chat_sessions(settings.db_path, limit=settings.max_chat_sessions),
    }


@app.post(
    "/api/chats", response_model=schemas.ChatSessionResponse, dependencies=[Depends(_verify_auth)]
)
async def api_create_chat(request: Request) -> dict[str, Any]:
    """Create or update a bounded chat session."""
    body = await _read_json_body(request)
    session_id = str(body.get("id") or f"chat-{uuid.uuid4().hex[:10]}").strip()
    title = str(body.get("title") or "New Chat").strip()
    model = str(body.get("model") or "router/auto").strip()
    return db.upsert_chat_session(
        settings.db_path,
        session_id=session_id,
        title=title,
        model=model,
        max_sessions=settings.max_chat_sessions,
    )


@app.get(
    "/api/chats/{session_id}",
    response_model=schemas.ChatSessionResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_get_chat(session_id: str) -> dict[str, Any]:
    """Retrieve a persisted chat session and its messages."""
    chat = db.get_chat_session(settings.db_path, session_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return chat


@app.post(
    "/api/chats/{session_id}/messages",
    response_model=schemas.ChatSessionResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_append_chat_message(session_id: str, request: Request) -> dict[str, Any]:
    """Persist a chat message turn with bounded per-session storage."""
    body = await _read_json_body(request)
    role = str(body.get("role", "")).strip()
    content = str(body.get("content", ""))
    if role not in {"user", "assistant"}:
        raise HTTPException(status_code=400, detail="role must be 'user' or 'assistant'")
    return db.append_chat_message(
        settings.db_path,
        session_id=session_id,
        role=role,
        content=content,
        meta=body.get("meta"),
        model=str(body.get("model") or "router/auto"),
        title=body.get("title"),
        max_sessions=settings.max_chat_sessions,
        max_messages=settings.max_messages_per_chat,
    )


@app.get("/api/chats/{session_id}/export", dependencies=[Depends(_verify_auth)])
def api_export_chat(session_id: str, format: str = "md") -> Response:
    """Export a chat session as Markdown or JSON."""
    chat = db.get_chat_session(settings.db_path, session_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat session not found")
    if format.lower() == "json":
        return Response(
            content=json.dumps(chat, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{session_id}.json"'},
        )
    lines = [f"# {chat['title']}", f"- Model: `{chat['model']}`", f"- Session: `{session_id}`", ""]
    for msg in chat["messages"]:
        heading = "User" if msg["role"] == "user" else "Assistant"
        lines.append(f"## {heading}")
        if msg.get("meta"):
            lines.append(f"*{msg['meta']}*")
        lines.append("")
        lines.append(msg["content"])
        lines.append("")
    return Response(
        content="\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{session_id}.md"'},
    )


@app.delete(
    "/api/chats/{session_id}",
    response_model=schemas.ChatDeleteResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_delete_chat(session_id: str) -> dict[str, Any]:
    """Delete a persisted chat session."""
    deleted = db.delete_chat_session(settings.db_path, session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"deleted": True, "id": session_id}


@app.post(
    "/api/chat/optimize-prompt",
    response_model=schemas.OptimizePromptResponse,
    dependencies=[Depends(_verify_auth)],
)
async def api_optimize_prompt(request: Request) -> dict[str, Any]:
    """Optimize a draft prompt using a $0 free model and return structured confirmation data."""
    body = await _read_json_body(request)
    raw_draft = str(body.get("draft") or "").strip()
    if not raw_draft:
        raise HTTPException(status_code=400, detail="Draft prompt cannot be empty")

    draft = (
        secret_guard.redact_text(raw_draft)[0] if settings.redact_outbound_secrets else raw_draft
    )
    target_model = str(body.get("target_model") or "router/coding").strip()
    attached_labels = [
        str(lbl).strip() for lbl in (body.get("attached_labels") or []) if str(lbl).strip()
    ][:12]
    user_answers = body.get("user_answers")
    answers_block = ""
    if isinstance(user_answers, list) and user_answers:
        pairs = [
            (
                f"- Q: {str(item.get('question', '')).strip()} "
                f"-> A: {str(item.get('answer', '')).strip()}"
            )
            for item in user_answers
            if isinstance(item, dict) and str(item.get("answer", "")).strip()
        ]
        if pairs:
            answers_block = "\n\nUser clarifications:\n" + "\n".join(pairs)

    sys_prompt = (
        "You are a concise AI Engineering Prompt Optimizer. Rewrite the user's draft into a "
        "crisp, unambiguous, token-efficient prompt for an AI coding assistant. Preserve exact "
        "intent without bloat. Return ONLY valid JSON with keys: "
        '"optimized_prompt" (string), '
        '"clarifying_questions" (array of 0-3 short strings if critical info is missing, else []), '
        '"rationale" (1 short sentence explaining what improved).'
    )
    ctx_note = f"\nAttached context labels: {', '.join(attached_labels)}" if attached_labels else ""
    user_prompt = (
        f"Target model/profile: {target_model}{ctx_note}\n\nDraft prompt:\n{draft}{answers_block}"
    )

    or_key = settings.openrouter_api_key.strip()
    has_or = bool(or_key and not or_key.startswith("sk-or-v1-replace"))
    ollama_base = settings.ollama_base_url.strip().rstrip("/")

    if has_or:
        snap = master_brain.get_master_brain_snapshot(settings)
        model_id = harness_opt.pick_free_optimizer_model(snap)
        url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": settings.openrouter_site_url,
            "X-Title": settings.openrouter_app_name,
        }
    elif ollama_base:
        model_id = settings.ollama_fallback_model.strip() or "qwen2.5-coder:7b"
        url = f"{ollama_base}/chat/completions"
        headers = {"Content-Type": "application/json"}
    else:
        raise HTTPException(
            status_code=400,
            detail="Configure OPENROUTER_API_KEY (or OLLAMA_BASE_URL) to optimize prompts.",
        )

    started = time.monotonic()
    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 900,
        "temperature": 0.2,
        "stream": False,
    }
    async with _upstream_client() as client:
        resp = await client.post(url, headers=headers, json=payload)

    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=_safe_json_error(resp))

    data = resp.json()
    choices = data.get("choices") or []
    raw_content = ""
    if choices and isinstance(choices[0], dict):
        raw_content = str((choices[0].get("message") or {}).get("content") or "")

    parsed = harness_opt.parse_optimizer_response(raw_content, draft)
    actual_model = str(data.get("model") or model_id)
    _record_usage(
        requested_model="router/free",
        primary_model=model_id,
        actual_model=actual_model,
        provider=data.get("provider") or ("ollama-local" if not has_or else None),
        usage={"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0},
        latency_ms=latency_ms,
        status=resp.status_code,
        tags={"session_id": "prompt-optimizer", "task_id": None, "repo": None, "mode": "optimize"},
        generation_id=data.get("id"),
    )
    opt_text = parsed["optimized_prompt"]
    return {
        "optimized_prompt": opt_text,
        "clarifying_questions": parsed["clarifying_questions"],
        "rationale": parsed["rationale"],
        "model_used": actual_model,
        "est_tokens_before": max(1, (len(draft) + 3) // 4),
        "est_tokens_after": max(1, (len(opt_text) + 3) // 4),
    }


@app.get(
    "/api/master-brain",
    response_model=schemas.MasterBrainResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_get_master_brain() -> dict[str, Any]:
    """Return cached Master Brain categorized catalog, auto-populating once if empty."""
    snap = master_brain.get_master_brain_snapshot(settings)
    if snap.get("total_models", 0) == 0:
        try:
            return master_brain.refresh_master_brain(
                settings,
                transport=app.state.sync_transport,
                top_n=5,
            )
        except (httpx.HTTPError, OSError, ValueError):
            pass
    return snap


@app.post(
    "/api/master-brain/refresh",
    response_model=schemas.MasterBrainResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_refresh_master_brain() -> dict[str, Any]:
    """Urgently refresh Master Brain rankings from live OpenRouter catalog."""
    return master_brain.refresh_master_brain(
        settings,
        transport=app.state.sync_transport,
        top_n=5,
    )


@app.get(
    "/api/master-brain/endpoints",
    response_model=schemas.MasterBrainEndpointsResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_master_brain_endpoints(model: str) -> dict[str, Any]:
    """Return live OpenRouter provider endpoints, quantization, and status for a model."""
    return master_brain.fetch_model_endpoints(
        settings,
        model,
        transport=app.state.sync_transport,
    )


app.include_router(routes_workspace.build_workspace_router(_verify_auth))
app.include_router(routes_hermes.build_hermes_router(_verify_auth))


@app.post(
    "/api/actions/daily-digest",
    response_model=schemas.ActionResultResponse,
    dependencies=[Depends(_verify_auth)],
)
def api_daily_digest(send: bool = True) -> dict[str, Any]:
    """Build today's FinOps digest and optionally send it to Telegram."""
    digest = alerts.build_daily_digest(settings)
    if not send:
        return {"ok": True, "detail": "generated", "digest": digest}
    ok, detail = alerts.send_telegram_message(
        settings,
        digest,
        transport=app.state.sync_transport,
    )
    return {"ok": ok, "detail": detail, "digest": digest}


async def _forward_to_ollama(
    *,
    payload: dict[str, Any],
    requested_model: str,
    tags: dict[str, str | None],
    started: float,
    req_id: str,
) -> JSONResponse:
    """Fall back to local Ollama / LM Studio at $0 cost for fast/autocomplete routes."""
    base = settings.ollama_base_url.strip().rstrip("/")
    ollama_url = f"{base}/chat/completions"
    local_model = settings.ollama_fallback_model.strip() or "qwen2.5-coder:7b"
    clean_payload = {
        k: v
        for k, v in payload.items()
        if k not in {"models", "route", "provider", "plugins", "stream_options"}
    }
    clean_payload["model"] = local_model
    clean_payload["stream"] = False

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0),
        transport=app.state.upstream_transport,
    ) as client:
        resp = await client.post(ollama_url, json=clean_payload)

    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code >= 400:
        _record_usage(
            requested_model=requested_model,
            primary_model=payload.get("model", requested_model),
            actual_model=local_model,
            provider="ollama-local",
            usage=None,
            latency_ms=latency_ms,
            status=resp.status_code,
            tags=tags,
        )
        return JSONResponse(status_code=resp.status_code, content=_safe_json_error(resp))

    data = resp.json()
    _record_usage(
        requested_model=requested_model,
        primary_model=payload.get("model", requested_model),
        actual_model=data.get("model", local_model),
        provider="ollama-local",
        usage={"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0},
        latency_ms=latency_ms,
        status=resp.status_code,
        tags=tags,
    )
    ollama_headers = {"X-Request-Id": req_id}
    set_dual_compat_header(ollama_headers, "Provider", "ollama-local")
    return JSONResponse(
        status_code=resp.status_code,
        content=data,
        headers=ollama_headers,
    )


@app.get(
    "/v1/models", response_model=schemas.ModelsListResponse, dependencies=[Depends(_verify_auth)]
)
def list_models() -> dict[str, Any]:
    """Expose virtual router/* profiles in OpenAI /v1/models format."""
    now = int(time.time())
    data = [
        {
            "id": name,
            "object": "model",
            "created": now,
            "owned_by": "orp-gateway",
            "description": cfg.description,
        }
        for name, cfg in profiles.items()
    ]
    return {"object": "list", "data": data}


async def _execute_chat_completion(request: Request, body: dict[str, Any]) -> Response:
    """Run routing, Loop Guard, secret redaction, budget checks, and OpenRouter proxy."""
    tags = _extract_tags(request, body)

    raw_model = str(body.get("model", "")).strip()
    routed_body = dict(body)
    if raw_model == "router/auto":
        routed_body["model"] = classify_auto_role(routed_body, mode=tags.get("mode"))

    spend = _current_month_spend_usd()
    loop_action_header: str | None = None
    messages = routed_body.get("messages")
    if isinstance(messages, list):
        session_key = tags.get("session_id") or "default"
        repeat_hash, loop_action = loop_guard.check(session_key, messages)
        if loop_action in {"escalate", "halt"} and repeat_hash is not None:
            current_role = str(routed_body.get("model", ""))
            can_escalate = (
                loop_action == "escalate"
                and spend < settings.soft_alert_usd
                and current_role != "router/reasoning"
            )
            if can_escalate:
                routed_body["model"] = "router/reasoning"
                loop_action_header = "escalated"
                db.record_loop_event(
                    settings.db_path,
                    session_id=session_key,
                    repeat_hash=repeat_hash,
                    action="escalated",
                    role=current_role,
                    model="router/reasoning",
                )
            else:
                db.record_loop_event(
                    settings.db_path,
                    session_id=session_key,
                    repeat_hash=repeat_hash,
                    action="halted",
                    role=current_role,
                    model=current_role,
                )
                await alerts.send_telegram_alert_once(
                    settings,
                    alert_key=f"loop:{session_key}:{repeat_hash}",
                    text=(
                        f"ORP Gateway Loop Halt: session={session_key}, "
                        f"role={current_role}, hash={repeat_hash}"
                    ),
                    transport=app.state.upstream_transport,
                )
                cooled_target = (
                    profiles[current_role].model if current_role in profiles else current_role
                )
                model_cooldown.record_failure(cooled_target)
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Loop detected (hash={repeat_hash}): repeated identical tool calls or "
                        "edit diffs; halting to prevent token burn."
                    ),
                )

    redacted_count = 0
    if settings.redact_outbound_secrets and isinstance(routed_body.get("messages"), list):
        cleaned_msgs, redacted_count = secret_guard.redact_messages(routed_body["messages"])
        if redacted_count > 0:
            routed_body["messages"] = cleaned_msgs
            logger.warning("Redacted %d outbound secret(s) before upstream forward", redacted_count)

    payload, requested_model, is_paid, fallbacks = _resolve_payload(routed_body)

    agent_hdr = (request.headers.get("x-cvsthra-agent-id") or "").strip()
    auth_hdr = request.headers.get("authorization")
    if auth_hdr and auth_hdr.startswith("Bearer "):
        caller = _authenticate_principal(auth_hdr)
        if caller.role == "agent":
            if agent_hdr and agent_hdr != caller.principal_id:
                raise HTTPException(status_code=403, detail="Cross-agent dispatch denied")
            agent_hdr = caller.principal_id
    if agent_hdr:
        estimated_cost = _estimate_request_cost_usd(payload)[0] if is_paid else 0.0
        try:
            agent_runtime.enforce_council_policy_for_task(
                settings.db_path,
                agent_id=agent_hdr,
                model=str(payload.get("model") or requested_model),
                budget_limit_usd=estimated_cost,
            )
        except agent_runtime.RuntimeSecurityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not is_paid and routed_body.get("tools"):
        raise HTTPException(
            status_code=400,
            detail=(
                "Free models are restricted to chat/testing only, not agentic tool workflows. "
                "Use router/coding or router/plan."
            ),
        )

    if is_paid and spend >= settings.monthly_cap_usd:
        if settings.ollama_base_url.strip() and requested_model in {
            "router/autocomplete",
            "router/fast",
        }:
            return await _forward_to_ollama(
                payload=payload,
                requested_model=requested_model,
                tags=tags,
                started=time.monotonic(),
                req_id=request.headers.get("x-request-id") or uuid.uuid4().hex[:12],
            )
        await alerts.send_telegram_alert_once(
            settings,
            alert_key=f"hard_cap:{db.current_utc_month()}",
            text=(
                f"ORP Gateway Hard Cap Reached: ${spend:.2f} / "
                f"${settings.monthly_cap_usd:.2f}. Paid routes blocked."
            ),
            transport=app.state.upstream_transport,
        )
        raise HTTPException(
            status_code=429,
            detail=(
                f"Monthly hard cap reached (${spend:.2f} / ${settings.monthly_cap_usd:.2f}). "
                "Use router/free or raise MONTHLY_CAP_USD."
            ),
        )
    if is_paid and spend >= settings.soft_alert_usd:
        logger.warning(
            "Soft spend alert: $%.2f / $%.2f reached this month.",
            spend,
            settings.monthly_cap_usd,
        )
        await alerts.send_telegram_alert_once(
            settings,
            alert_key=f"soft_alert:{db.current_utc_month()}",
            text=(
                f"ORP Gateway Soft Alert: ${spend:.2f} / "
                f"${settings.monthly_cap_usd:.2f} reached. "
                "reasoning/plan escalations halted."
            ),
            transport=app.state.upstream_transport,
        )
        if requested_model in _ESCALATION_ROLES:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Soft alert buffer reached (${spend:.2f} / ${settings.monthly_cap_usd:.2f}): "
                    "halting reasoning/plan escalations to preserve buffer."
                ),
            )

    url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
    headers = _openrouter_headers()
    if requested_model.startswith("custom:"):
        try:
            custom_target = custom_providers.resolve_custom_target(requested_model, settings)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if custom_target is not None:
            provider_cfg, custom_model_name, custom_key = custom_target
            url = f"{provider_cfg['base_url'].rstrip('/')}/chat/completions"
            if app.state.upstream_transport is None:
                try:
                    custom_providers.validate_endpoint_destination(url)
                except ValueError as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
            headers = {"Content-Type": "application/json"}
            if custom_key:
                headers["Authorization"] = f"Bearer {custom_key}"
            for k in ("models", "route", "provider", "plugins"):
                payload.pop(k, None)
            payload["model"] = custom_model_name
    req_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    started = time.monotonic()

    selected_account_id: str | None = None
    meta_header = (
        resolve_compat_header(request.headers, "X-CVSTHRA-Meta-Router", "X-ORP-Meta-Router") or ""
    ).strip()
    routing_policy = str(body.get("routing_policy") or "").strip().lower()
    if meta_header == "1" or routing_policy in {"free_first", "free_only"}:
        force_free_only = routing_policy == "free_only" or not is_paid
        routing_req = meta_router.RoutingRequest(
            requested_model=str(body.get("model") or "router/auto"),
            required_capabilities=(["tools"] if routed_body.get("tools") else [])
            + (["streaming"] if routed_body.get("stream") else []),
            free_only=force_free_only,
            paid_fallback_permitted=False if force_free_only else bool(is_paid),
            correlation_id=req_id,
        )
        accounts = provider_pool.list_provider_accounts_sanitized(settings.db_path)
        decision = meta_router.select_route(routing_req, accounts)
        if decision.selected_account_id is None:
            raise HTTPException(
                status_code=503,
                detail=f"No eligible provider route: {', '.join(decision.reason_codes)}",
            )
        selected_account_id = decision.selected_account_id
        if decision.selected_provider == "ollama" and settings.ollama_base_url.strip():
            return await _forward_to_ollama(
                payload=payload,
                requested_model=requested_model,
                tags=tags,
                started=started,
                req_id=req_id,
            )
        if not requested_model.startswith("custom:") and selected_account_id.startswith("custom:"):
            custom_pid = selected_account_id.split(":", 1)[1].strip().lower()
            configured = next(
                (p for p in custom_providers.list_providers(settings) if p.get("id") == custom_pid),
                None,
            )
            if configured is None:
                raise HTTPException(
                    status_code=503,
                    detail=f"Selected custom provider '{custom_pid}' is not configured",
                )
            candidate_models = configured.get("models") or []
            sel_model = str(decision.selected_model or "")
            target_model = (
                sel_model
                if sel_model and not sel_model.startswith("router/")
                else (str(candidate_models[0]) if candidate_models else payload["model"])
            )
            try:
                provider_cfg, resolved_model, custom_key = custom_providers.resolve_custom_target(
                    f"custom:{custom_pid}/{target_model}",
                    settings,
                )
            except ValueError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            base_url = str(provider_cfg.get("base_url") or "").rstrip("/")
            url = f"{base_url}/chat/completions"
            if app.state.upstream_transport is None:
                try:
                    custom_providers.validate_endpoint_destination(url)
                except ValueError as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
            headers = {"Content-Type": "application/json"}
            if custom_key:
                headers["Authorization"] = f"Bearer {custom_key}"
            payload = {**payload, "model": resolved_model}
            for k in ("models", "route", "provider", "plugins"):
                payload.pop(k, None)
            fallbacks = []

    reservation_id: str | None = None
    strict_budget = (
        bool(getattr(settings, "strict_budget", False))
        or bool(body.get("strict_budget"))
        or (
            resolve_compat_header(request.headers, "X-CVSTHRA-Strict-Budget", "X-ORP-Strict-Budget")
            or ""
        ).strip()
        == "1"
    )
    if is_paid:
        estimated, pricing_known = _estimate_request_cost_usd(payload)
        if strict_budget and not pricing_known:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown model pricing for '{payload.get('model')}' under strict_budget; "
                    "select a model with verified pricing or disable strict_budget."
                ),
            )
        reservation_id = db.reserve_budget(
            settings.db_path,
            amount_usd=estimated,
            soft_alert_usd=settings.soft_alert_usd,
            hard_cap_usd=settings.monthly_cap_usd,
        )
        if reservation_id is None:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Monthly hard cap reached: this request's estimated cost "
                    f"(${estimated:.4f}) would exceed the ${settings.monthly_cap_usd:.2f} cap "
                    "including in-flight reservations. Use router/free or raise MONTHLY_CAP_USD."
                ),
            )
    keep_ambiguous_hold = False
    try:
        resp = await _dispatch_chat_completion(
            request=request,
            payload=payload,
            requested_model=requested_model,
            is_paid=is_paid,
            fallbacks=fallbacks,
            url=url,
            headers=headers,
            tags=tags,
            loop_action_header=loop_action_header,
            redacted_count=redacted_count,
            req_id=req_id,
            started=started,
            reservation_id=reservation_id,
            selected_account_id=selected_account_id,
        )
        if resp.headers.get("X-CVSTHRA-Cost-Status") == "unknown_cost":
            keep_ambiguous_hold = True
        return resp
    except httpx.ConnectError:
        # Confirmed pre-dispatch connection failure: release reservation.
        raise
    except httpx.HTTPError:
        # Post-connect / timeout error may be billable upstream; mark durable unknown_cost hold.
        if is_paid and reservation_id is not None:
            keep_ambiguous_hold = True
            db.mark_reservation_unknown_cost(
                settings.db_path, reservation_id, note="ambiguous_http_error"
            )
        raise
    finally:
        if not payload.get("stream") and not keep_ambiguous_hold:
            db.release_budget_reservation(settings.db_path, reservation_id)


async def _dispatch_chat_completion(
    *,
    request: Request,
    payload: dict[str, Any],
    requested_model: str,
    is_paid: bool,
    fallbacks: list[str],
    url: str,
    headers: dict[str, str],
    tags: dict[str, Any],
    loop_action_header: str | None,
    redacted_count: int,
    req_id: str,
    started: float,
    reservation_id: str | None = None,
    selected_account_id: str | None = None,
) -> Response:

    if not payload.get("stream"):
        try:
            db.mark_reservation_dispatched(settings.db_path, reservation_id)
            async with _upstream_client() as client:
                is_openrouter_path = (
                    not requested_model.startswith("custom:")
                    and url == f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
                )
                async with otel.gen_ai_inference_span(
                    enabled=settings.otel_enabled and is_openrouter_path,
                    payload=payload,
                    requested_model=requested_model,
                    is_paid=is_paid,
                ) as gen_ai_span:
                    db.mark_reservation_dispatched(settings.db_path, reservation_id)
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code in _TRANSIENT_STATUS_CODES and fallbacks:
                        model_cooldown.record_failure(payload["model"])
                        retry_payload = {**payload, "model": fallbacks[0]}
                        resp = await client.post(url, headers=headers, json=retry_payload)
                    final_data: dict[str, Any] | None = None
                    if resp.status_code < 400:
                        try:
                            final_data = resp.json()
                        except ValueError:
                            final_data = None
                    otel.record_final_response(
                        gen_ai_span, status_code=resp.status_code, data=final_data
                    )
        except httpx.HTTPError as exc:
            if selected_account_id:
                stage = "timeout" if isinstance(exc, httpx.TimeoutException) else "pre_dispatch"
                failure = meta_router.classify_provider_failure(stage=stage)
                if failure.health_status != "healthy":
                    provider_pool.record_health_observation(
                        settings.db_path,
                        selected_account_id,
                        provider_pool.HealthObservation(
                            health_status=failure.health_status,  # type: ignore[arg-type]
                            cooldown_until=failure.cooldown_until,
                            last_error_code=None,
                            updated_at=datetime.now(timezone.utc).isoformat(),
                        ),
                    )
            model_cooldown.record_failure(payload["model"])
            if settings.ollama_base_url.strip() and requested_model in {
                "router/autocomplete",
                "router/fast",
            }:
                return await _forward_to_ollama(
                    payload=payload,
                    requested_model=requested_model,
                    tags=tags,
                    started=started,
                    req_id=req_id,
                )
            raise
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            if selected_account_id and resp.status_code in {401, 402, 403, 429}:
                retry_after_raw = resp.headers.get("retry-after")
                retry_after_sec: int | None = None
                if retry_after_raw and retry_after_raw.strip().isdigit():
                    retry_after_sec = int(retry_after_raw.strip())
                failure = meta_router.classify_provider_failure(
                    status_code=resp.status_code,
                    retry_after_seconds=retry_after_sec,
                )
                if failure.health_status != "healthy":
                    provider_pool.record_health_observation(
                        settings.db_path,
                        selected_account_id,
                        provider_pool.HealthObservation(
                            health_status=failure.health_status,  # type: ignore[arg-type]
                            cooldown_until=failure.cooldown_until,
                            last_error_code=resp.status_code,
                            updated_at=datetime.now(timezone.utc).isoformat(),
                        ),
                    )
            if resp.status_code in _TRANSIENT_STATUS_CODES or resp.status_code in {429, 500}:
                model_cooldown.record_failure(payload["model"])
            if (
                resp.status_code >= 500
                and settings.ollama_base_url.strip()
                and requested_model in {"router/autocomplete", "router/fast"}
            ):
                return await _forward_to_ollama(
                    payload=payload,
                    requested_model=requested_model,
                    tags=tags,
                    started=started,
                    req_id=req_id,
                )
            _record_usage(
                requested_model=requested_model,
                primary_model=payload["model"],
                actual_model=payload["model"],
                provider=None,
                usage=None,
                latency_ms=latency_ms,
                status=resp.status_code,
                tags=tags,
            )
            return JSONResponse(status_code=resp.status_code, content=_safe_json_error(resp))
        data = resp.json()
        actual = data.get("model", payload["model"])
        model_cooldown.record_success(actual)
        has_usage = isinstance(data.get("usage"), dict)
        _record_usage(
            requested_model=requested_model,
            primary_model=payload["model"],
            actual_model=data.get("model", payload["model"]),
            provider=data.get("provider"),
            usage=data.get("usage"),
            latency_ms=latency_ms,
            status=resp.status_code,
            tags=tags,
            generation_id=data.get("id"),
            cost_status=(
                "unknown_cost"
                if (is_paid and not has_usage)
                else ("zero_confirmed" if not is_paid else "known")
            ),
        )
        resp_headers: dict[str, str] = {"X-Request-Id": req_id}
        if loop_action_header:
            set_dual_compat_header(resp_headers, "Loop-Action", loop_action_header)
        if redacted_count > 0:
            set_dual_compat_header(resp_headers, "Secrets-Redacted", str(redacted_count))
        if is_paid and reservation_id is not None and not has_usage:
            # Missing usage on a billable 200 response: mark durable unknown_cost hold.
            db.mark_reservation_unknown_cost(
                settings.db_path, reservation_id, note="missing_usage_200"
            )
            resp_headers["X-CVSTHRA-Cost-Status"] = "unknown_cost"
            return JSONResponse(status_code=resp.status_code, content=data, headers=resp_headers)
        return JSONResponse(status_code=resp.status_code, content=data, headers=resp_headers)

    async def stream_openrouter() -> AsyncIterator[bytes]:
        actual_model = payload["model"]
        actual_provider: str | None = None
        final_usage: dict[str, Any] | None = None
        generation_id: str | None = None
        status_code = 200
        recorded = False
        try:
            db.mark_reservation_dispatched(settings.db_path, reservation_id)
            async with _upstream_client() as client:
                target_payload = payload
                async with client.stream("POST", url, headers=headers, json=target_payload) as resp:
                    if resp.status_code in _TRANSIENT_STATUS_CODES and fallbacks:
                        await resp.aread()
                        target_payload = {**payload, "model": fallbacks[0]}
                        actual_model = fallbacks[0]
                        async with client.stream(
                            "POST", url, headers=headers, json=target_payload
                        ) as fb_resp:
                            status_code = fb_resp.status_code
                            if fb_resp.status_code >= 400:
                                err_bytes = await fb_resp.aread()
                                yield err_bytes
                                return
                            async for line in fb_resp.aiter_lines():
                                if line.startswith("data: ") and line != "data: [DONE]":
                                    try:
                                        chunk = json.loads(line[6:])
                                        actual_model = chunk.get("model", actual_model)
                                        if chunk.get("id"):
                                            generation_id = str(chunk["id"])
                                        if chunk.get("provider"):
                                            actual_provider = str(chunk["provider"])
                                        if chunk.get("usage"):
                                            final_usage = chunk["usage"]
                                    except json.JSONDecodeError:
                                        pass
                                yield (line + "\n").encode("utf-8")
                    else:
                        status_code = resp.status_code
                        if resp.status_code >= 400:
                            if selected_account_id and resp.status_code in {401, 402, 403, 429}:
                                failure = meta_router.classify_provider_failure(
                                    status_code=resp.status_code,
                                )
                                if failure.health_status != "healthy":
                                    provider_pool.record_health_observation(
                                        settings.db_path,
                                        selected_account_id,
                                        provider_pool.HealthObservation(
                                            health_status=failure.health_status,  # type: ignore[arg-type]
                                            cooldown_until=failure.cooldown_until,
                                            last_error_code=resp.status_code,
                                            updated_at=datetime.now(timezone.utc).isoformat(),
                                        ),
                                    )
                            err_bytes = await resp.aread()
                            yield err_bytes
                            return
                        async for line in resp.aiter_lines():
                            if line.startswith("data: ") and line != "data: [DONE]":
                                try:
                                    chunk = json.loads(line[6:])
                                    actual_model = chunk.get("model", actual_model)
                                    if chunk.get("id"):
                                        generation_id = str(chunk["id"])
                                    if chunk.get("provider"):
                                        actual_provider = str(chunk["provider"])
                                    if chunk.get("usage"):
                                        final_usage = chunk["usage"]
                                except json.JSONDecodeError:
                                    pass
                            yield (line + "\n").encode("utf-8")
            recorded = True
            _record_usage(
                requested_model=requested_model,
                primary_model=payload["model"],
                actual_model=actual_model,
                provider=actual_provider,
                usage=final_usage,
                latency_ms=int((time.monotonic() - started) * 1000),
                status=status_code,
                tags=tags,
                generation_id=generation_id,
            )
        finally:
            if not recorded:
                _record_usage(
                    requested_model=requested_model,
                    primary_model=payload["model"],
                    actual_model=actual_model,
                    provider=actual_provider,
                    usage=final_usage,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status=499 if status_code == 200 else status_code,
                    tags=tags,
                    generation_id=generation_id,
                    cost_status=(
                        "unknown_cost"
                        if (is_paid and status_code < 400 and final_usage is None)
                        else "known"
                    ),
                )
            # Release only on >=400 rejection or completed stream with usage (or free route).
            confirmed_non_billable = status_code >= 400
            settled_with_usage = recorded and (final_usage is not None or not is_paid)
            if confirmed_non_billable or settled_with_usage:
                db.release_budget_reservation(settings.db_path, reservation_id)
            elif is_paid and reservation_id is not None:
                db.mark_reservation_unknown_cost(
                    settings.db_path, reservation_id, note="partial_or_unmetered_stream"
                )

    resp_headers: dict[str, str] = {"X-Request-Id": req_id}
    if loop_action_header:
        set_dual_compat_header(resp_headers, "Loop-Action", loop_action_header)
    if redacted_count > 0:
        set_dual_compat_header(resp_headers, "Secrets-Redacted", str(redacted_count))
    return StreamingResponse(
        stream_openrouter(), media_type="text/event-stream", headers=resp_headers
    )


@app.post("/v1/chat/completions", dependencies=[Depends(_verify_auth)])
async def chat_completions(request: Request) -> Any:
    """Proxy OpenAI-compatible chat completions (streaming & non-streaming) to OpenRouter."""
    body = await _read_json_body(request)
    return await _execute_chat_completion(request, body)


@app.post("/v1/messages", dependencies=[Depends(_verify_anthropic_or_bearer_auth)])
async def anthropic_messages(request: Request) -> Any:
    """Anthropic Messages API (/v1/messages) adapter for Claude Code and Anthropic SDKs."""
    raw_body = await _read_json_body(request)
    requested_model = str(raw_body.get("model") or "router/coding")
    openai_body = anthropic_adapter.anthropic_to_openai_request(raw_body)
    resp = await _execute_chat_completion(request, openai_body)
    if isinstance(resp, StreamingResponse):
        return StreamingResponse(
            anthropic_adapter.stream_openai_to_anthropic_sse(
                resp.body_iterator,
                requested_model=requested_model,
            ),
            media_type="text/event-stream",
            headers=dict(resp.headers),
        )
    if resp.status_code >= 400:
        return resp
    data = json.loads(resp.body.decode("utf-8"))
    return JSONResponse(
        status_code=resp.status_code,
        content=anthropic_adapter.openai_to_anthropic_response(
            data,
            requested_model=requested_model,
        ),
        headers=dict(resp.headers),
    )


@app.post("/v1/responses", dependencies=[Depends(_verify_auth)])
async def openai_responses(request: Request) -> Any:
    """OpenAI Responses API (/v1/responses) adapter for OpenCode, Codex CLI, and SDKs."""
    raw_body = await _read_json_body(request)
    requested_model = str(raw_body.get("model") or "router/coding")
    openai_body = responses_adapter.responses_to_openai_request(raw_body)
    resp = await _execute_chat_completion(request, openai_body)
    if isinstance(resp, StreamingResponse):
        return StreamingResponse(
            responses_adapter.stream_openai_to_responses_sse(
                resp.body_iterator,
                requested_model=requested_model,
            ),
            media_type="text/event-stream",
            headers=dict(resp.headers),
        )
    if resp.status_code >= 400:
        return resp
    data = json.loads(resp.body.decode("utf-8"))
    return JSONResponse(
        status_code=resp.status_code,
        content=responses_adapter.openai_to_responses_response(
            data,
            requested_model=requested_model,
        ),
        headers=dict(resp.headers),
    )


###############################################################################
# Council Governance API Endpoints
###############################################################################


@app.post("/api/constitution")
async def api_create_constitution(
    request: Request,
    principal: _PrincipalContext = Depends(_require_owner),
) -> dict[str, Any]:
    """Create a new constitution version (owner-only)."""
    raw_body = await _read_json_body(request)
    try:
        rec = council_constitution.create_constitution(
            db_path=settings.db_path,
            created_by=principal.principal_id,
            changes_summary=raw_body.get("changes_summary", ""),
            payload=raw_body.get("payload", {}),
            version=raw_body.get("version"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"constitution": rec.to_dict()}


@app.get("/api/constitution", dependencies=[Depends(_verify_auth)])
def api_load_constitution(version: int | None = None) -> dict[str, Any]:
    """Load a constitution version from the configured Gateway ledger."""
    rec = council_constitution.load_constitution(settings.db_path, version=version)
    if rec is None:
        raise HTTPException(status_code=404, detail="Constitution not found")
    return {"constitution": rec.to_dict()}


@app.get("/api/constitution/history", dependencies=[Depends(_verify_auth)])
def api_constitution_history() -> dict[str, Any]:
    """Get full constitution history."""
    history = council_constitution.get_constitution_history(settings.db_path)
    return {"history": [h.to_dict() for h in history]}


@app.post("/api/permission-profile")
async def api_create_permission_profile(
    request: Request,
    principal: _PrincipalContext = Depends(_require_owner),
) -> dict[str, Any]:
    """Create a new permission profile (owner-only)."""
    raw_body = await _read_json_body(request)
    profile = council_permissions.create_permission_profile(
        db_path=settings.db_path,
        agent_id=raw_body.get("agent_id", "unknown"),
        created_by=principal.principal_id,
        allowed_tools=raw_body.get("allowed_tools"),
        denied_tools=raw_body.get("denied_tools"),
        allowed_models=raw_body.get("allowed_models"),
        denied_models=raw_body.get("denied_models"),
        allowed_providers=raw_body.get("allowed_providers"),
        denied_providers=raw_body.get("denied_providers"),
        allowed_actions=raw_body.get("allowed_actions"),
        denied_actions=raw_body.get("denied_actions"),
        max_budget_usd=raw_body.get("max_budget_usd"),
        max_runtime_seconds=raw_body.get("max_runtime_seconds"),
        parent_profile=raw_body.get("parent_profile"),
        description=raw_body.get("description", ""),
    )
    return {"profile": profile.to_dict()}


@app.get("/api/permission-profile")
def api_load_permission_profile(
    agent_id: str,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Load a permission profile by agent_id (agents may only read their own profile)."""
    if principal.role == "agent" and agent_id != principal.principal_id:
        raise HTTPException(status_code=403, detail="Cross-agent permission profile access denied")
    profile = council_permissions.load_permission_profile(settings.db_path, agent_id=agent_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Permission profile not found")
    return {"profile": profile.to_dict()}


@app.get(
    "/api/permission-profile/effective",
    response_model=schemas.EffectivePermissionProfileResponse,
)
def api_effective_permissions(
    agent_id: str,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Get effective permissions with inheritance (agents may only read their own)."""
    if principal.role == "agent" and agent_id != principal.principal_id:
        raise HTTPException(status_code=403, detail="Cross-agent effective permissions denied")
    eff = council_permissions.effective_permissions(settings.db_path, agent_id=agent_id)
    return {
        "profile": eff.to_dict(),
        "deny_by_default": council_permissions.DENY_BY_DEFAULT,
    }


@app.post("/api/interrupt")
async def api_record_interrupt(
    request: Request,
    principal: _PrincipalContext = Depends(_authenticate_principal),
) -> dict[str, Any]:
    """Record an interrupt request (agents may only interrupt their own tasks)."""
    raw_body = await _read_json_body(request)
    task_id = raw_body.get("task_id", "unknown")
    if principal.role == "agent" and task_id != "unknown":
        task = agent_runtime.get_task(settings.db_path, task_id)
        if task is not None and task.assigned_agent != principal.principal_id:
            raise HTTPException(status_code=403, detail="Cross-agent interrupt denied")
    ir = council_interrupt_redirect.record_interrupt_request(
        db_path=settings.db_path,
        request_id=raw_body.get("request_id", f"req-{uuid.uuid4().hex[:8]}"),
        task_id=task_id,
        run_id=raw_body.get("run_id", "unknown"),
        requested_by=principal.principal_id,
        reason=raw_body.get("reason", ""),
    )
    return {"interrupt_request": ir._asdict()}


@app.post("/api/interrupt/confirm")
async def api_confirm_interrupt(
    request: Request,
    principal: _PrincipalContext = Depends(_require_owner),
) -> dict[str, Any]:
    """Confirm an interrupt request (owner-only)."""
    raw_body = await _read_json_body(request)
    result = council_interrupt_redirect.confirm_interrupt(
        db_path=settings.db_path,
        request_id=raw_body.get("request_id"),
        confirmed_by=principal.principal_id,
    )
    return {"confirmed": result}


@app.get(
    "/api/interrupt/confirmed/{request_id}",
    response_model=dict,
    dependencies=[Depends(_verify_auth)],
)
def api_is_interrupt_confirmed(request_id: str) -> dict[str, Any]:
    """Check if an interrupt is confirmed."""
    confirmed = council_interrupt_redirect.is_interrupt_confirmed(
        settings.db_path, request_id=request_id
    )
    requested = council_interrupt_redirect.is_interrupt_requested(
        settings.db_path, request_id=request_id
    )
    return {"confirmed": confirmed, "requested": requested}


@app.post("/api/redirect")
async def api_record_redirect(
    request: Request,
    principal: _PrincipalContext = Depends(_require_owner),
) -> dict[str, Any]:
    """Record a redirect (owner-only)."""
    raw_body = await _read_json_body(request)
    rr = council_interrupt_redirect.record_redirect(
        db_path=settings.db_path,
        redirect_id=raw_body.get("redirect_id", f"redir-{uuid.uuid4().hex[:8]}"),
        from_task_id=raw_body.get("from_task_id", "unknown"),
        to_agent_id=raw_body.get("to_agent_id", "unknown"),
        to_model=raw_body.get("to_model", "unknown"),
        reason=raw_body.get("reason", ""),
        approved_by=principal.principal_id,
    )
    return {"redirect": rr.to_dict()}


@app.get(
    "/api/redirect/can/{to_agent_id}",
    response_model=dict,
    dependencies=[Depends(_verify_auth)],
)
def api_can_redirect(
    agent_id: str,
    to_agent_id: str,
    allowed_providers: str | None = None,
) -> dict[str, Any]:
    """Check if a redirect is allowed for an agent."""
    result = council_interrupt_redirect.can_redirect(
        db_path=settings.db_path,
        agent_id=agent_id,
        to_agent_id=to_agent_id,
        allowed_providers=allowed_providers.split(",") if allowed_providers else None,
    )
    return {"can_redirect": result}
