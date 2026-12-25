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
            source="sync:ollama_local",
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
