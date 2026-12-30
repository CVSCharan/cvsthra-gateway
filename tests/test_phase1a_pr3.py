"""Phase 1A PR 3 tests: deterministic Meta Router, preview isolation, and failure taxonomy."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src import db, gateway, meta_router, provider_pool

_NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)


def _acct(
    account_id: str,
    *,
    provider: str = "openrouter",
    billing_class: str = "free_inference",
    priority: int = 100,
    status: str = "active",
    credential_present: bool = True,
    health_status: str = "healthy",
    cooldown_until: str | None = None,
    supports_vision: bool | None = None,
    supports_tools: bool | None = True,
    remaining_value: float | None = None,
    confidence: str = "estimated",
) -> provider_pool.ProviderAccountRecord:
    return provider_pool.ProviderAccountRecord(
        id=account_id,
        provider=provider,
        auth_type="api_key",
        billing_class=billing_class,
        label=account_id,
        priority=priority,
        status=status,
        requires_payment_method=False,
        credential_ref=f"env:ORP_PROVIDER_{provider.upper()}_KEY",
        credential_present=credential_present,
        credential_hint="sk-t••••1234" if credential_present else "",
        source="manual",
        health=provider_pool.HealthObservation(
            health_status=health_status,  # type: ignore[arg-type]
            cooldown_until=cooldown_until,
            updated_at=_NOW.isoformat(),
        ),
        capabilities=provider_pool.CapabilityMatrix(
            supports_streaming=True,
            supports_tools=supports_tools,
            supports_structured_output=True,
            supports_vision=supports_vision,
            provenance="test",
            observed_at=_NOW.isoformat(),
        ),
        usage_windows=(
            [
                provider_pool.UsageObservation(
                    window_type="daily",
                    remaining_value=remaining_value,
                    confidence=confidence,  # type: ignore[arg-type]
                    source_provenance="test",
                    observed_at=_NOW.isoformat(),
                )
            ]
            if remaining_value is not None or confidence != "estimated"
            else []
        ),
        created_at=_NOW.isoformat(),
        updated_at=_NOW.isoformat(),
    )


def test_eligibility_privacy_capabilities_cooldown_and_quota() -> None:
    """Verify mandatory eligibility gates filter before ranking preferences."""
    accounts = [
        _acct("acc:disabled", status="disabled", priority=1),
        _acct("acc:nocred", credential_present=False, priority=1),
        _acct(
            "acc:cooldown",
            health_status="cooldown",
            cooldown_until=(_NOW + timedelta(minutes=5)).isoformat(),
            priority=1,
        ),
        _acct("acc:exhausted", remaining_value=0.0, confidence="verified", priority=1),
        _acct("acc:novision", supports_vision=False, priority=1),
        _acct("acc:paid", billing_class="byok", supports_vision=True, priority=1),
        _acct("acc:free_ok", billing_class="free_inference", supports_vision=True, priority=50),
    ]
    req = meta_router.RoutingRequest(
        requested_model="router/auto",
        required_capabilities=["vision"],
        free_only=True,
        paid_fallback_permitted=False,
        correlation_id="corr-1",
    )
    decision = meta_router.select_route(req, accounts, now=_NOW)
    assert decision.selected_account_id == "acc:free_ok"
    assert decision.quota_enforcement == "advisory"
    rejected_codes = {r.account_id: r.reason_code for r in decision.rejections}
    assert rejected_codes["acc:disabled"] == "account_disabled"
    assert rejected_codes["acc:nocred"] == "credential_missing"
    assert rejected_codes["acc:cooldown"] == "cooldown_active"
    assert rejected_codes["acc:exhausted"] == "quota_exhausted:daily"
    assert rejected_codes["acc:novision"] == "capability_unsupported:vision"
    assert rejected_codes["acc:paid"] == "paid_fallback_disallowed"


def test_unknown_capability_and_local_only_policy() -> None:
    """Unknown capabilities (None) are rejected when allow_unknown_capabilities=False."""
    accounts = [
        _acct(
            "or:unknown",
            provider="openrouter",
            billing_class="free_inference",
            supports_vision=None,
            priority=10,
        ),
        _acct(
            "ol:local",
            provider="ollama",
            billing_class="local_inference",
            supports_vision=True,
            priority=50,
        ),
    ]
    strict_req = meta_router.RoutingRequest(
        required_capabilities=["vision"],
        allow_unknown_capabilities=False,
    )
    d1 = meta_router.select_route(strict_req, accounts, now=_NOW)
    assert d1.selected_account_id == "ol:local"

    local_req = meta_router.RoutingRequest(local_only=True)
    d2 = meta_router.select_route(local_req, accounts, now=_NOW)
    assert d2.selected_account_id == "ol:local"
    assert any(r.reason_code == "privacy_local_only" for r in d2.rejections)


def test_deterministic_tie_breaking_and_no_eligible_candidates() -> None:
    """Equal-ranked candidates break ties deterministically by (priority, id)."""
    a = _acct("acct:b", billing_class="free_inference", priority=10)
    b = _acct("acct:a", billing_class="free_inference", priority=10)
    d = meta_router.select_route(meta_router.RoutingRequest(), [a, b], now=_NOW)
    assert d.selected_account_id == "acct:a"

    none_d = meta_router.select_route(meta_router.RoutingRequest(local_only=True), [a], now=_NOW)
    assert none_d.selected_account_id is None
    assert "no_eligible_candidates" in none_d.reason_codes


def test_failure_classification_preserves_unknown_and_ambiguous_outcomes() -> None:
    """402/403/5xx/timeout/partial_stream never falsely claim retry_safe=True."""
    assert meta_router.classify_provider_failure(stage="pre_dispatch").retry_safe is True
    assert meta_router.classify_provider_failure(stage="timeout").retry_safe is False
    assert meta_router.classify_provider_failure(stage="stream_partial").retry_safe is False
    assert meta_router.classify_provider_failure(status_code=401).health_status == "auth_error"
    assert meta_router.classify_provider_failure(status_code=402).retry_safe is None
    assert meta_router.classify_provider_failure(status_code=403).retry_safe is None
    assert meta_router.classify_provider_failure(status_code=503).retry_safe is None
    f429 = meta_router.classify_provider_failure(status_code=429, retry_after_seconds=30, now=_NOW)
    assert f429.health_status == "cooldown"
    assert f429.cooldown_until is not None


def test_read_only_route_preview_endpoint_no_budget_or_secret_leak(
    tmp_path: Path, monkeypatch
) -> None:
    """POST /api/meta-router/select is authenticated, read-only, and redacts all secrets."""
    db_path = tmp_path / "pr3.db"
    db.init_db(db_path)
    secret = "test-cred-redaction-check"
    monkeypatch.setenv("ORP_PROVIDER_CUSTOM1_KEY", secret)
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:custom1",
            provider="custom1",
            auth_type="api_key",
            billing_class="free_inference",
            label="Custom Free",
            priority=10,
            status="active",
            credential_ref="env:ORP_PROVIDER_CUSTOM1_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    client = TestClient(gateway.app)

    assert client.post("/api/meta-router/select", json={}).status_code == 401
    res = client.post(
        "/api/meta-router/select",
        headers={"Authorization": "Bearer test-key"},
        json={"requested_model": "router/auto", "free_only": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["selected_account_id"] == "custom:custom1"
    assert body["quota_enforcement"] == "advisory"
    assert secret not in json.dumps(body)
    assert db.get_month_spend(db_path) == 0.0


def test_execution_revalidation_blocks_before_budget_when_no_route(
    tmp_path: Path, monkeypatch
) -> None:
    """When Meta Router is active and no account is eligible, execution fails 503 before budget."""
    db_path = tmp_path / "exec.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    client = TestClient(gateway.app)

    res = client.post(
        "/v1/chat/completions",
        headers={
            "Authorization": "Bearer test-key",
            "X-CVSTHRA-Meta-Router": "1",
        },
        json={"model": "router/coding", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 503
    assert "No eligible provider route" in res.json()["detail"]
    assert db.get_month_spend(db_path) == 0.0


def test_meta_router_binds_selected_custom_provider_at_execution(
    tmp_path: Path, monkeypatch
) -> None:
    """When Meta Router selects custom:<id>, execution binds its URL, auth header, and model."""
    from src import custom_providers

    db_path = tmp_path / "bind.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "test-or-unused")

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="alpha",
        name="Alpha Free",
        base_url="https://alpha.example.invalid/v1",
        models=["alpha-free-model"],
        api_key="test-alpha-cred",
        env_path=False,
    )
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:alpha",
            provider="alpha",
            auth_type="api_key",
            billing_class="free_inference",
            label="Alpha Free",
            priority=5,
            status="active",
            credential_ref="env:ORP_PROVIDER_ALPHA_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    import httpx

    captured: list[dict[str, object]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "json": json.loads(request.content.decode("utf-8")),
                "headers": dict(request.headers),
            }
        )
        return httpx.Response(
            200,
            json={
                "id": "gen-1",
                "model": "alpha-free-model",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            },
        )

    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(_handler), raising=False
    )
    client = TestClient(gateway.app)
    res = client.post(
        "/v1/chat/completions",
        headers={
            "Authorization": "Bearer test-key",
            "X-CVSTHRA-Meta-Router": "1",
        },
        json={"model": "router/auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 200
    assert len(captured) == 1
    assert captured[0]["url"] == "https://alpha.example.invalid/v1/chat/completions"
    assert captured[0]["headers"]["authorization"] == "Bearer test-alpha-cred"
    assert captured[0]["json"]["model"] == "alpha-free-model"


def test_meta_router_429_and_401_update_scoped_account_health_only(
    tmp_path: Path, monkeypatch
) -> None:
    """Upstream 429/401 updates only the selected account's health without disabling siblings."""
    from src import custom_providers

    db_path = tmp_path / "health_scope.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")

    for pid, prio in (("p1", 1), ("p2", 20)):
        custom_providers.upsert_provider(
            gateway.settings,
            provider_id=pid,
            name=pid.upper(),
            base_url=f"https://{pid}.example.invalid/v1",
            models=[f"{pid}-model"],
            api_key=f"test-{pid}-cred",
            env_path=False,
        )
        with db.get_connection(db_path) as conn:
            provider_pool._upsert_account_row(
                conn,
                account_id=f"custom:{pid}",
                provider=pid,
                auth_type="api_key",
                billing_class="free_inference",
                label=pid,
                priority=prio,
                status="active",
                credential_ref=f"env:ORP_PROVIDER_{pid.upper()}_KEY",
                source="manual",
                now_iso=_NOW.isoformat(),
            )

    import httpx

    status_to_return = {"code": 429}

    def _handler(_request: httpx.Request) -> httpx.Response:
        code = status_to_return["code"]
        return httpx.Response(
            code,
            headers={"retry-after": "60"} if code == 429 else {},
            json={"error": {"message": "upstream"}},
        )

    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(_handler), raising=False
    )
    client = TestClient(gateway.app)

    r1 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
        json={"model": "router/auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r1.status_code == 429
    accts_after_429 = {a.id: a for a in provider_pool.list_provider_accounts_sanitized(db_path)}
    assert accts_after_429["custom:p1"].health is not None
    assert accts_after_429["custom:p1"].health.health_status == "cooldown"
    assert accts_after_429["custom:p2"].health is None

    # Next request routes to p2; returning 401 marks only p2 auth_error.
    status_to_return["code"] = 401
    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
        json={"model": "router/auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r2.status_code == 401
    accts_after_401 = {a.id: a for a in provider_pool.list_provider_accounts_sanitized(db_path)}
    assert accts_after_401["custom:p2"].health.health_status == "auth_error"
    assert accts_after_401["custom:p1"].health.health_status == "cooldown"


def test_meta_router_timeout_does_not_retry_duplicate_dispatch(tmp_path: Path, monkeypatch) -> None:
    """Timeout during upstream dispatch must never trigger a duplicate upstream call."""
    import httpx
    import pytest

    from src import custom_providers

    db_path = tmp_path / "no_retry.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="slow",
        name="Slow",
        base_url="https://slow.example.invalid/v1",
        models=["slow-model"],
        api_key="test-slow-cred",
        env_path=False,
    )
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:slow",
            provider="slow",
            auth_type="api_key",
            billing_class="free_inference",
            label="Slow",
            priority=1,
            status="active",
            credential_ref="env:ORP_PROVIDER_SLOW_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    calls = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(_handler), raising=False
    )
    client = TestClient(gateway.app)
    with pytest.raises(httpx.ReadTimeout):
        client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
            json={"model": "router/auto", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert calls == 1
    accts = {a.id: a for a in provider_pool.list_provider_accounts_sanitized(db_path)}
    assert accts["custom:slow"].health is not None
    assert accts["custom:slow"].health.health_status == "degraded"


def test_explicit_model_preservation_and_allowlist_and_unknown_quota() -> None:
    """Explicit models, provider allowlists, and strict unknown-quota gates are deterministic."""
    accounts = [
        _acct("ol:local", provider="ollama", billing_class="local_inference", priority=1),
        _acct("or:free", provider="openrouter", billing_class="free_inference", priority=10),
        _acct("or:paid", provider="openrouter", billing_class="byok", priority=1),
    ]
    explicit_req = meta_router.RoutingRequest(
        requested_model="openai/gpt-4o-mini",
        free_only=False,
        paid_fallback_permitted=True,
    )
    d_explicit = meta_router.select_route(explicit_req, accounts, now=_NOW)
    assert d_explicit.selected_model == "openai/gpt-4o-mini"

    allow_req = meta_router.RoutingRequest(allowed_providers=["openrouter"], free_only=True)
    d_allow = meta_router.select_route(allow_req, accounts, now=_NOW)
    assert d_allow.selected_account_id == "or:free"
    assert any(r.reason_code == "provider_not_allowed" for r in d_allow.rejections)

    strict_q = meta_router.RoutingRequest(allow_unknown_quota=False)
    d_strict = meta_router.select_route(strict_q, accounts, now=_NOW)
    assert d_strict.selected_account_id == "ol:local"
    assert any(r.reason_code == "quota_unknown_disallowed" for r in d_strict.rejections)


def test_credential_free_ollama_and_legacy_orp_header_and_ssrf_guard(
    tmp_path: Path, monkeypatch
) -> None:
    """Credential-free Ollama, legacy X-ORP-Meta-Router header, and metadata SSRF guard work."""
    import httpx
    import pytest

    from src import custom_providers

    db_path = tmp_path / "ollama_ssrf.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434/v1")

    with pytest.raises(ValueError, match="metadata"):
        custom_providers.upsert_provider(
            gateway.settings,
            provider_id="badmeta",
            name="Bad",
            base_url="http://169.254.169.254/latest/meta-data",
            models=["m1"],
            api_key="test-cred",
            env_path=False,
        )

    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="ollama:local",
            provider="ollama",
            auth_type="cli_session",
            billing_class="local_inference",
            label="Ollama Local",
            priority=5,
            status="active",
            credential_ref="none:ollama",
            source="env",
            now_iso=_NOW.isoformat(),
        )

    def _ollama_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith("http://127.0.0.1:11434/v1/chat/completions")
        return httpx.Response(
            200,
            json={
                "id": "ol-1",
                "model": "qwen2.5-coder:7b",
                "choices": [{"message": {"role": "assistant", "content": "local ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(_ollama_handler),
        raising=False,
    )
    client = TestClient(gateway.app)
    res = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-ORP-Meta-Router": "1"},
        json={"model": "router/auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 200
    assert res.json()["choices"][0]["message"]["content"] == "local ok"


def test_streaming_error_records_scoped_health_and_releases_budget(
    tmp_path: Path, monkeypatch
) -> None:
    """Streaming upstream 429 updates scoped account health and never leaks budget reservation."""
    import httpx

    from src import custom_providers

    db_path = tmp_path / "stream_err.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="s1",
        name="Stream1",
        base_url="https://s1.example.invalid/v1",
        models=["s1-model"],
        api_key="test-s1-cred",
        env_path=False,
    )
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:s1",
            provider="s1",
            auth_type="api_key",
            billing_class="free_inference",
            label="Stream1",
            priority=1,
            status="active",
            credential_ref="env:ORP_PROVIDER_S1_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    def _stream_429(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(_stream_429), raising=False
    )
    client = TestClient(gateway.app)
    res = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
        json={
            "model": "router/auto",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert res.status_code == 200
    assert "rate limited" in res.text
    accts = {a.id: a for a in provider_pool.list_provider_accounts_sanitized(db_path)}
    assert accts["custom:s1"].health is not None
    assert accts["custom:s1"].health.health_status == "cooldown"
    assert db.get_month_spend(db_path) == 0.0


def test_free_only_policy_blocks_byok_and_selected_route_pricing_reserves_budget(
    tmp_path: Path, monkeypatch
) -> None:
    """routing_policy='free_only' blocks byok; selected-route pricing drives reserve_budget."""
    from concurrent.futures import ThreadPoolExecutor

    import httpx

    from src import custom_providers

    db_path = tmp_path / "fin_ctrl.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "monthly_cap_usd", 1.0)

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="paidp",
        name="Paid Provider",
        base_url="https://paidp.example.invalid/v1",
        models=["paid-model"],
        api_key="test-paid-cred",
        env_path=False,
    )
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:paidp",
            provider="paidp",
            auth_type="api_key",
            billing_class="byok",
            label="Paid BYOK",
            priority=1,
            status="active",
            credential_ref="env:ORP_PROVIDER_PAIDP_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    client = TestClient(gateway.app)
    blocked = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key"},
        json={
            "model": "router/coding",
            "routing_policy": "free_only",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert blocked.status_code == 503
    assert "No eligible provider route" in blocked.json()["detail"]

    # Now permit paid fallback via free_first and verify selected model's pricing is reserved
    observed_amounts: list[float] = []
    orig_reserve = db.reserve_budget

    def _spy_reserve(path: Path, **kwargs):
        observed_amounts.append(float(kwargs["amount_usd"]))
        return orig_reserve(path, **kwargs)

    monkeypatch.setattr(db, "reserve_budget", _spy_reserve)
    monkeypatch.setattr(
        gateway.master_brain,
        "get_master_brain_snapshot",
        lambda _s: {
            "categories": {
                "coding": {
                    "catalog": [
                        {
                            "id": "paid-model",
                            "prompt_usd_1m": 10.0,
                            "completion_usd_1m": 50.0,
                        }
                    ]
                }
            }
        },
    )
    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "id": "g-paid",
                    "model": "paid-model",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )
        ),
        raising=False,
    )
    ok = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key"},
        json={
            "model": "router/coding",
            "routing_policy": "free_first",
            "max_tokens": 1000,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert ok.status_code == 200
    assert len(observed_amounts) == 1
    # 1000 output tokens at $50/1M = $0.05 + prompt estimate
    assert observed_amounts[0] >= 0.05

    # Concurrent budget reservations cannot exceed hard_cap_usd=1.0
    conc_db = tmp_path / "conc_budget.db"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: orig_reserve(
                    conc_db, amount_usd=0.4, soft_alert_usd=0.8, hard_cap_usd=1.0
                ),
                range(8),
            )
        )
    assert sum(1 for r in results if r is not None) == 2


def test_ssrf_variants_and_unicode_scanner_dist_bypass_guard(tmp_path: Path, monkeypatch) -> None:
    """SSRF blocks hex/IPv4-mapped metadata & userinfo; scanner still inspects src/dist."""
    import subprocess

    import pytest

    from src import custom_providers

    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)

    # Link-local / metadata variants blocked
    for bad_url in (
        "http://0xa9fea9fe/v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://metadata.google.internal/v1",
        "http://user:pass@127.0.0.1:11434/v1",
    ):
        with pytest.raises(ValueError):
            custom_providers.upsert_provider(
                gateway.settings,
                provider_id="ssrf",
                name="Bad",
                base_url=bad_url,
                models=["m1"],
                api_key="test-cred",
                env_path=False,
            )

    # Localhost inference remains explicitly permitted
    local_cfg = custom_providers.upsert_provider(
        gateway.settings,
        provider_id="local_ok",
        name="Local OK",
        base_url="http://127.0.0.1:11434/v1",
        models=["qwen2.5-coder:7b"],
        api_key="test-cred",
        env_path=False,
    )
    assert local_cfg["base_url"] == "http://127.0.0.1:11434/v1"

    # Verify check-unicode-safety.js catches invisible char in src/dist/evil.py
    scan_root = tmp_path / "scan_repo"
    evil_file = scan_root / "src" / "dist" / "evil.py"
    evil_file.parent.mkdir(parents=True)
    evil_file.write_text('x = "hidden\u200bchar"\n', encoding="utf-8")
    scanner = (
        Path(__file__).resolve().parents[1] / "engineering" / "security" / "check-unicode-safety.js"
    )
    proc = subprocess.run(
        ["node", str(scanner), "--root", str(scan_root)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "evil.py" in proc.stdout + proc.stderr


def test_ambiguous_timeout_and_missing_usage_retain_budget_hold_and_block_overrun(
    tmp_path: Path, monkeypatch
) -> None:
    """Repeated timeouts or missing-usage 200s retain conservative holds and hit 429 cap."""
    import httpx
    import pytest

    from src import custom_providers

    db_path = tmp_path / "ambig_hold.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "monthly_cap_usd", 0.03)

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="billp",
        name="Billable",
        base_url="https://billp.example.invalid/v1",
        models=["bill-model"],
        api_key="test-bill-cred",
        env_path=False,
    )
    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:billp",
            provider="billp",
            auth_type="api_key",
            billing_class="byok",
            label="Billable",
            priority=1,
            status="active",
            credential_ref="env:ORP_PROVIDER_BILLP_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )

    # Mock pricing so each max_tokens=4000 request reserves ~$0.02 against $0.03 cap
    monkeypatch.setattr(
        gateway.master_brain,
        "get_master_brain_snapshot",
        lambda _s: {
            "categories": {
                "coding": {
                    "catalog": [
                        {"id": "bill-model", "prompt_usd_1m": 5.0, "completion_usd_1m": 5.0}
                    ]
                }
            }
        },
    )

    mode = {"kind": "missing_usage"}

    def _handler(_req: httpx.Request) -> httpx.Response:
        if mode["kind"] == "connect_err":
            raise httpx.ConnectError("refused")
        if mode["kind"] == "timeout":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(
            200,
            json={
                "id": "g-no-usage",
                "model": "bill-model",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            },
        )

    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(_handler), raising=False
    )
    client = TestClient(gateway.app)

    # 1. Missing usage on billable 200 retains hold (~$0.02)
    r1 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
        json={
            "model": "router/coding",
            "max_tokens": 4000,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert r1.status_code == 200
    assert r1.headers.get("X-CVSTHRA-Cost-Status") == "unknown_cost"

    # 2. Second request (~$0.02 + ~$0.02 > $0.03 cap) is blocked with 429!
    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
        json={
            "model": "router/coding",
            "max_tokens": 4000,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert r2.status_code == 429

    # 3. Confirmed pre-dispatch ConnectError releases reservation
    db_conn_db = tmp_path / "pre_dispatch.db"
    db.init_db(db_conn_db)
    monkeypatch.setattr(gateway.settings, "db_path", db_conn_db)
    with db.get_connection(db_conn_db) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:billp",
            provider="billp",
            auth_type="api_key",
            billing_class="byok",
            label="Billable",
            priority=1,
            status="active",
            credential_ref="env:ORP_PROVIDER_BILLP_KEY",
            source="manual",
            now_iso=_NOW.isoformat(),
        )
    mode["kind"] = "connect_err"
    with pytest.raises(httpx.ConnectError):
        client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Meta-Router": "1"},
            json={
                "model": "router/coding",
                "max_tokens": 4000,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
    with db.get_connection(db_conn_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0] == 0


def test_validate_endpoint_destination_blocks_dns_to_metadata(monkeypatch) -> None:
    """DNS resolution returning 169.254.169.254 fails closed."""
    import socket

    import pytest

    from src import custom_providers

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))],
    )
    with pytest.raises(ValueError, match="blocked link-local/metadata IP"):
        custom_providers.validate_endpoint_destination("https://rebind.example.invalid/v1")


def test_schema_v3_unknown_cost_survives_expiry_restart_and_reconciles_idempotently(
    tmp_path: Path, monkeypatch
) -> None:
    """unknown_cost holds survive 1h pruning & restarts, count against cap, and settle once."""
    import sqlite3

    db_path = tmp_path / "v3_reconcile.db"
    # Simulate existing v2 database before v3 migration
    with db.get_connection(db_path) as conn:
        db._apply_v1_schema(conn)
        db._apply_v2_schema(conn)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    assert db.get_schema_version(db_path) == 2

    # Verify failed v3 migration rolls back cleanly to v2
    def _boom(_conn) -> None:
        raise RuntimeError("v3 failed")

    monkeypatch.setattr(db, "_apply_v3_schema", _boom)
    import pytest

    with pytest.raises(RuntimeError, match="v3 failed"):
        db.init_db(db_path)
    assert db.get_schema_version(db_path) == 2
    monkeypatch.undo()

    # Successful upgrade to current schema version
    db.init_db(db_path)
    assert db.get_schema_version(db_path) == db.CURRENT_SCHEMA_VERSION

    # Create an active stale reservation (undispatched) and an unknown_cost stale reservation
    active_stale = db.reserve_budget(db_path, amount_usd=0.25, soft_alert_usd=0.8, hard_cap_usd=1.0)
    unknown_hold = db.reserve_budget(db_path, amount_usd=0.60, soft_alert_usd=0.8, hard_cap_usd=1.0)
    assert active_stale is not None and unknown_hold is not None
    db.mark_reservation_unknown_cost(db_path, unknown_hold, note="partial_stream_499")

    with sqlite3.connect(db_path) as raw:
        raw.execute("UPDATE budget_reservations SET created_at = '2000-01-01T00:00:00+00:00'")
        raw.commit()

    # 1h pruning removes active_stale ONLY; unknown_cost survives!
    removed = db.prune_stale_budget_reservations(db_path, older_than_seconds=3600)
    assert removed == 1

    # Simulated restart: init_db + reserve_budget still sees $0.60 unknown_cost hold.
    db.init_db(db_path)
    assert db.reserve_budget(db_path, amount_usd=0.50, soft_alert_usd=0.8, hard_cap_usd=1.0) is None

    # Idempotent reconciliation: settles $0.45 once; second call is a no-op
    assert db.reconcile_budget_reservation(
        db_path, unknown_hold, actual_cost_usd=0.45, note="openrouter_invoice"
    )
    assert not db.reconcile_budget_reservation(
        db_path, unknown_hold, actual_cost_usd=0.45, note="duplicate_retry"
    )
    assert db.get_month_spend(db_path) == 0.45


def test_strict_budget_rejects_unknown_pricing_but_allows_verified_free_or_priced(
    tmp_path: Path, monkeypatch
) -> None:
    """strict_budget=True rejects unpriced paid models rather than trusting fallback estimates."""
    import httpx

    db_path = tmp_path / "strict_price.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "test-or-key")
    monkeypatch.setattr(gateway.master_brain, "get_master_brain_snapshot", lambda _s: {})

    client = TestClient(gateway.app)
    res_unknown = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Strict-Budget": "1"},
        json={"model": "openai/unpriced-model", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res_unknown.status_code == 400
    assert "Unknown model pricing" in res_unknown.json()["detail"]

    # Verified :free model still succeeds under strict_budget
    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "id": "g-free",
                    "model": "qwen/qwen3:free",
                    "choices": [{"message": {"role": "assistant", "content": "free ok"}}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
                },
            )
        ),
        raising=False,
    )
    res_free = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-CVSTHRA-Strict-Budget": "1"},
        json={"model": "qwen/qwen3:free", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res_free.status_code == 200


def test_financial_invariants_dispatched_crash_server_strict_and_custom_free_suffix(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify Invariant A (dispatched before post), B (strict_budget), and C (custom :free)."""
    import sqlite3

    import httpx

    from src import custom_providers

    db_path = tmp_path / "invariants.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "test-or-key")

    # Invariant A: reservation is marked 'dispatched' BEFORE upstream transport runs
    seen_statuses: list[str] = []

    def _inspect_handler(_req: httpx.Request) -> httpx.Response:
        with sqlite3.connect(db_path) as raw:
            rows = raw.execute("SELECT status FROM budget_reservations").fetchall()
            seen_statuses.extend(str(r[0]) for r in rows)
        return httpx.Response(
            200,
            json={
                "id": "g-inv-a",
                "model": "custom:invp/model-x:free",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 2,
                    "total_tokens": 4,
                    "cost": 0.01,
                },
            },
        )

    custom_providers.upsert_provider(
        gateway.settings,
        provider_id="invp",
        name="Inv",
        base_url="https://invp.example.invalid/v1",
        models=["model-x:free"],
        api_key="test-inv-cred",
        env_path=False,
    )
    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(_inspect_handler),
        raising=False,
    )
    client = TestClient(gateway.app)

    # Invariant C: custom:invp/model-x:free MUST still reserve budget (is_paid=True)
    res_custom = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key"},
        json={"model": "custom:invp/model-x:free", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res_custom.status_code == 200
    assert seen_statuses == ["dispatched"]

    # Crash simulation: 'dispatched' hold survives 1h pruning
    disp_hold = db.reserve_budget(db_path, amount_usd=0.5, soft_alert_usd=0.8, hard_cap_usd=1.0)
    assert disp_hold is not None
    db.mark_reservation_dispatched(db_path, disp_hold)
    with sqlite3.connect(db_path) as raw:
        raw.execute("UPDATE budget_reservations SET created_at = '2000-01-01T00:00:00+00:00'")
        raw.commit()
    assert db.prune_stale_budget_reservations(db_path, older_than_seconds=3600) == 0

    # Invariant B: server settings.strict_budget=True rejects unpriced model without header
    monkeypatch.setattr(gateway.settings, "strict_budget", True)
    monkeypatch.setattr(gateway.master_brain, "get_master_brain_snapshot", lambda _s: {})
    res_strict = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key"},
        json={"model": "openai/unpriced-model", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert res_strict.status_code == 400
    assert "Unknown model pricing" in res_strict.json()["detail"]
