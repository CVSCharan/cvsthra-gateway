"""Phase 1C (1C-01): Quota intelligence, promo credit expiry & Model Benchmark Lab tests."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from src import db, gateway, quota_benchmark
from src.config import Settings
from src.provider_pool import UsageObservation, record_usage_observation


def _seed_account(
    db_path: Path,
    *,
    account_id: str,
    provider: str,
    billing_class: str,
    label: str,
    expires_at: str | None,
) -> None:
    db.init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO provider_accounts (
                id, provider, auth_type, billing_class, label, priority, status,
                requires_payment_method, expires_at, credential_ref, source,
                created_at, updated_at
            ) VALUES (?, ?, 'api_key', ?, ?, 10, 'active', 0, ?, 'env:TEST_SECRET',
                      'manual', ?, ?)
            """,
            (account_id, provider, billing_class, label, expires_at, now_iso, now_iso),
        )
        conn.commit()


def test_promo_expiry_alerts_and_quota_forecast_intelligence(tmp_path: Path) -> None:
    """Promo expiry alerts and burn-rate forecasts preserve unknown NULLs and zero secrets."""
    db_path = tmp_path / "gw.db"
    ref_now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)

    _seed_account(
        db_path,
        account_id="acct-expired",
        provider="groq",
        billing_class="promotional_credit",
        label="Groq Promo",
        expires_at=(ref_now - timedelta(hours=4)).isoformat(),
    )
    _seed_account(
        db_path,
        account_id="acct-soon",
        provider="together",
        billing_class="free_trial",
        label="Together Trial",
        expires_at=(ref_now + timedelta(days=2)).isoformat(),
    )
    _seed_account(
        db_path,
        account_id="acct-healthy",
        provider="openrouter",
        billing_class="free_inference",
        label="OpenRouter Free",
        expires_at=(ref_now + timedelta(days=30)).isoformat(),
    )

    # Known quota: 800 used of 1000 in 24h window with 20h elapsed -> 40/hr -> 5h left < 4h?
    # Set resets_at = ref_now + 12h (12h elapsed -> 800/12 = 66.67/hr -> 3.0h left < 12h => at risk)
    record_usage_observation(
        db_path,
        "acct-soon",
        UsageObservation(
            window_type="daily",
            used=800.0,
            limit_value=1000.0,
            remaining_value=200.0,
            resets_at=(ref_now + timedelta(hours=12)).isoformat(),
            confidence="verified",
            source_provenance="provider_header",
            observed_at=ref_now.isoformat(),
        ),
    )
    # Unknown quota remains honestly None
    record_usage_observation(
        db_path,
        "acct-healthy",
        UsageObservation(
            window_type="daily",
            used=None,
            limit_value=None,
            remaining_value=None,
            confidence="estimated",
            source_provenance="unknown",
            observed_at=ref_now.isoformat(),
        ),
    )

    report = quota_benchmark.get_quota_intelligence_summary(
        db_path, warn_within_days=7, now=ref_now
    )
    assert report.expired_count == 1
    assert report.expiring_soon_count == 1
    assert report.at_risk_windows == 1
    dumped = json.dumps(report.model_dump())
    assert "TEST_SECRET" not in dumped

    soon_forecast = [f for f in report.forecasts if f.account_id == "acct-soon"][0]
    assert soon_forecast.utilization_ratio == 0.8
    assert soon_forecast.projected_exhaustion_before_reset is True
    assert soon_forecast.estimated_hours_to_exhaustion is not None

    healthy_forecast = [f for f in report.forecasts if f.account_id == "acct-healthy"][0]
    assert healthy_forecast.utilization_ratio is None
    assert healthy_forecast.projected_exhaustion_before_reset is None


def test_benchmark_lab_harness_leaderboard_and_gateway_api(tmp_path: Path) -> None:
    """Model Benchmark Lab scores quality, latency, cost per success, and exposes auth APIs."""
    db_path = tmp_path / "gw-bench.db"
    cfg = Settings(
        db_path=db_path,
        openrouter_api_key="sk-or-v1-test",
        gateway_api_key="bench-gw-secret",
    )

    def perfect_transport(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        msgs = body["messages"][0]["content"]
        if "read_file" in msgs:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path":"src/config.py"}',
                                        }
                                    }
                                ]
                            }
                        }
                    ],
                    "usage": {"cost": 0.001},
                },
            )
        if "valid JSON" in msgs:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"status":"ok","count":2}'}}],
                    "usage": {"cost": 0.001},
                },
            )
        if "def multiply" in msgs:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "def multiply(a, b): return a * b"}}],
                    "usage": {"cost": 0.001},
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "47"}}], "usage": {"cost": 0.001}},
        )

    res = quota_benchmark.run_benchmark_suite(
        "qwen/qwen3-coder:free",
        cfg,
        transport=httpx.MockTransport(perfect_transport),
    )
    assert res.total_cases == 4
    assert res.passed_cases == 4
    assert res.pass_rate == 1.0
    assert res.tool_call_accuracy == 1.0
    assert res.total_cost_usd == 0.004
    assert res.cost_per_success_usd == 0.001
    assert db.get_schema_version(db_path) == db.CURRENT_SCHEMA_VERSION

    # Verify Gateway API endpoints enforce auth and return persisted leaderboard
    orig_settings = gateway.settings
    orig_transport = gateway.app.state.sync_transport
    gateway.settings = cfg
    gateway.app.state.sync_transport = httpx.MockTransport(perfect_transport)
    try:
        client = TestClient(gateway.app)
        assert client.get("/api/quota/intelligence").status_code == 401
        assert client.get("/api/benchmarks").status_code == 401
        assert client.post("/api/actions/benchmark", json={"model_id": "m"}).status_code == 401

        headers = {"Authorization": "Bearer bench-gw-secret"}
        qi = client.get("/api/quota/intelligence", headers=headers)
        assert qi.status_code == 200
        assert "expiry_alerts" in qi.json()

        run_resp = client.post(
            "/api/actions/benchmark",
            headers=headers,
            json={"model_id": "meta-llama/llama-3.3-70b-instruct:free", "suite_name": "core-v1"},
        )
        assert run_resp.status_code == 200
        assert run_resp.json()["pass_rate"] == 1.0

        lb_resp = client.get("/api/benchmarks", headers=headers)
        assert lb_resp.status_code == 200
        assert len(lb_resp.json()["runs"]) == 2
        assert len(lb_resp.json()["leaderboard"]) == 2
    finally:
        gateway.settings = orig_settings
        gateway.app.state.sync_transport = orig_transport


def test_stale_quota_unknown_benchmark_cost_and_paid_guard(tmp_path: Path) -> None:
    """Stale/invalid quota preserves None; unknown cost != 0.0; paid live benchmark blocked."""
    import pytest

    db_path = tmp_path / "gw-stale.db"
    ref_now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
    _seed_account(
        db_path,
        account_id="acct-stale",
        provider="groq",
        billing_class="free_inference",
        label="Stale Groq",
        expires_at=None,
    )
    record_usage_observation(
        db_path,
        "acct-stale",
        UsageObservation(
            window_type="5h",
            used=50.0,
            limit_value=100.0,
            remaining_value=50.0,
            confidence="estimated",
            source_provenance="header",
            observed_at=(ref_now - timedelta(hours=24)).isoformat(),
        ),
    )
    forecasts = quota_benchmark.forecast_quota_exhaustion(db_path, now=ref_now)
    assert len(forecasts) == 1
    assert forecasts[0].burn_rate_per_hour is None
    assert forecasts[0].projected_exhaustion_before_reset is None

    cfg = Settings(db_path=db_path, openrouter_api_key="sk-or-v1-test")

    def no_cost_transport(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "47"}}]})

    res = quota_benchmark.run_benchmark_suite(
        "qwen/qwen3-coder:free",
        cfg,
        cases=[quota_benchmark.DEFAULT_BENCHMARK_CASES[-1]],
        transport=httpx.MockTransport(no_cost_transport),
    )
    assert res.execution_mode == "fixture_mock"
    assert res.total_cost_usd is None
    assert res.cost_per_success_usd is None
    summaries = quota_benchmark.list_benchmark_runs(db_path)
    assert summaries[0].total_cost_usd is None
    assert summaries[0].execution_mode == "fixture_mock"

    with pytest.raises(PermissionError, match="allow_paid=True"):
        quota_benchmark.run_benchmark_suite("openai/gpt-4o", cfg, transport=None, allow_paid=False)
