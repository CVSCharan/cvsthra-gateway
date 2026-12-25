"""Phase 1A PR 2 tests: SQLite v2 migrations, tri-state capabilities, credential refs, and sync."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src import db, gateway, provider_pool
from src.config import Settings


def test_sqlite_v2_fresh_v0_v1_concurrent_and_rollback(tmp_path: Path, monkeypatch) -> None:
    """Verify fresh v2 init, v0->v2, v1->v2, concurrency, FK cascade, and failure rollback."""
    # 1. Fresh DB -> v2 + idempotent repeat
    fresh = tmp_path / "fresh.db"
    db.init_db(fresh)
    assert db.get_schema_version(fresh) == db.CURRENT_SCHEMA_VERSION
    db.init_db(fresh)
    assert db.get_schema_version(fresh) == db.CURRENT_SCHEMA_VERSION

    # 2. Concurrent initialization
    conc = tmp_path / "concurrent.db"
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: db.init_db(conc), range(8)))
    assert db.get_schema_version(conc) == db.CURRENT_SCHEMA_VERSION

    # 3. Legacy v0 -> v2 preserves data
    v0 = tmp_path / "v0.db"
    with sqlite3.connect(v0) as c:
        c.execute(
            "CREATE TABLE budget_state (month TEXT PRIMARY KEY, spent_usd REAL, "
            "soft_alert_usd REAL, hard_cap_usd REAL, updated_at TEXT)"
        )
        c.execute("INSERT INTO budget_state VALUES ('2026-12', 3.5, 10.0, 15.0, 'now')")
    db.init_db(v0)
    assert db.get_schema_version(v0) == db.CURRENT_SCHEMA_VERSION
    assert db.get_month_spend(v0, month="2026-12") == 3.5

    # 4. Existing v1 -> v2 + mid-migration failure rollback keeps v1
    v1 = tmp_path / "v1.db"
    with db.get_connection(v1) as c:
        db._apply_v1_schema(c)
        c.commit()
    assert db.get_schema_version(v1) == 1

    def boom(_conn) -> None:
        raise RuntimeError("v2 migration failed")

    monkeypatch.setattr(db, "_apply_v2_schema", boom)
    with pytest.raises(RuntimeError, match="v2 migration failed"):
        db.init_db(v1)
    assert db.get_schema_version(v1) == 1
    monkeypatch.undo()

    db.init_db(v1)
    assert db.get_schema_version(v1) == db.CURRENT_SCHEMA_VERSION

    # 5. Future unsupported version v99 rejected without mutation
    with sqlite3.connect(v1) as c:
        c.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="Unsupported database schema version 99"):
        db.init_db(v1)
    assert db.get_schema_version(v1) == 99


def test_sqlite_v2_foreign_keys_and_unique_constraints(tmp_path: Path) -> None:
    """Verify ON DELETE CASCADE and UNIQUE(account_id, window_type) constraints."""
    db_path = tmp_path / "fk.db"
    db.init_db(db_path)

    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="test:acct",
            provider="test",
            auth_type="api_key",
            billing_class="free_inference",
            label="Test",
            priority=10,
            status="active",
            credential_ref="env:TEST_API_KEY",
            source="manual",
            now_iso="2026-12-25T00:00:00+00:00",
        )
    provider_pool.record_usage_observation(
        db_path,
        "test:acct",
        provider_pool.UsageObservation(
            window_type="daily",
            used=10.0,
            limit_value=None,
            remaining_value=None,
            confidence="estimated",
            source_provenance="local_ledger",
            observed_at="2026-12-25T00:00:00+00:00",
        ),
    )
    with db.get_connection(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO provider_account_usage (
                    account_id, window_type, confidence, source_provenance, observed_at
                ) VALUES ('test:acct', 'daily', 'verified', 'dup', 'now')
                """
            )
        conn.execute("DELETE FROM provider_accounts WHERE id = 'test:acct'")
        remaining = conn.execute("SELECT COUNT(*) FROM provider_account_usage").fetchone()[0]
        assert remaining == 0


def test_credential_ref_resolver_strict_allowlist_and_no_secret_leak(monkeypatch) -> None:
    """Verify env:/keychain:/none:ollama schemes and rejection of raw/unsafe refs."""
    secret_val = "sk-or-v1-supersecret987654321"
    monkeypatch.setenv("TEST_PROVIDER_KEY", secret_val)

    env_res = provider_pool.resolve_credential("env:TEST_PROVIDER_KEY")
    assert env_res.present is True
    assert env_res.masked_hint == "sk-o••••4321"
    assert secret_val not in env_res.model_dump_json()

    missing_res = provider_pool.resolve_credential("env:ORP_PROVIDER_MISSING_XYZ")
    assert missing_res.present is False

    kc_res = provider_pool.resolve_credential(
        "keychain:openrouter.default",
        keychain_lookup=lambda k: secret_val if k == "openrouter.default" else None,
    )
    assert kc_res.present is True
    assert secret_val not in kc_res.model_dump_json()

    local_res = provider_pool.resolve_credential("none:ollama")
    assert local_res.present is True

    for bad_ref in (
        secret_val,
        "file:///etc/passwd",
        "http://evil.example/key",
        "env:BAD;rm -rf /",
        "env:GATEWAY_API_KEY",
        "env:DATABASE_URL",
        "env:JWT_SECRET",
        "env:TELEGRAM_BOT_TOKEN",
        "keychain:../etc/passwd",
        "none:other",
    ):
        with pytest.raises(ValueError):
            provider_pool.parse_credential_ref(bad_ref)


def test_tristate_capabilities_and_quota_unknown_preservation(tmp_path: Path) -> None:
    """Verify None (unknown) is never coerced to False (unsupported) or 0."""
    db_path = tmp_path / "caps.db"
    db.init_db(db_path)

    with db.get_connection(db_path) as conn:
        provider_pool._upsert_account_row(
            conn,
            account_id="custom:tri",
            provider="tri",
            auth_type="api_key",
            billing_class="free_inference",
            label="Tri",
            priority=50,
            status="active",
            credential_ref="env:TRI_KEY",
            source="manual",
            now_iso="2026-12-25T00:00:00+00:00",
        )
    provider_pool.upsert_capabilities(
        db_path,
        "custom:tri",
        provider_pool.CapabilityMatrix(
            supports_streaming=True,
            supports_structured_output=False,
            supports_vision=None,
            provenance="manual_probe",
            observed_at="2026-12-25T00:00:00+00:00",
        ),
    )
    provider_pool.record_usage_observation(
        db_path,
        "custom:tri",
        provider_pool.UsageObservation(
            window_type="5h",
            used=None,
            limit_value=None,
            remaining_value=None,
            confidence="manual",
            source_provenance="user_note",
            observed_at="2026-12-25T00:00:00+00:00",
        ),
    )
    provider_pool.record_health_observation(
        db_path,
        "custom:tri",
        provider_pool.HealthObservation(
            health_status="cooldown",
            cooldown_until="2026-12-25T01:00:00+00:00",
            last_error_code=429,
            last_failure_scope="rate_limit_cooldown",
            updated_at="2026-12-25T00:00:00+00:00",
        ),
    )

    with pytest.raises(ValidationError):
        provider_pool.UsageObservation(
            window_type="daily",
            remaining_value=-1.0,
            confidence="verified",
            observed_at="now",
        )

    accounts = provider_pool.list_provider_accounts_sanitized(db_path)
    assert len(accounts) == 1
    acct = accounts[0]
    assert acct.capabilities.supports_streaming is True
    assert acct.capabilities.supports_structured_output is False
    assert acct.capabilities.supports_vision is None
    assert acct.usage_windows[0].remaining_value is None
    assert acct.usage_windows[0].confidence == "manual"
    assert acct.health is not None and acct.health.last_error_code == 429


def test_idempotent_sync_preserves_user_edits_and_never_leaks_secrets(
    tmp_path: Path, monkeypatch
) -> None:
    """Startup sync is idempotent, preserves manual accounts/priorities, and masks keys."""
    db_path = tmp_path / "sync.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "providers.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "bansos",
                        "name": "Bansos",
                        "base_url": "https://bansos.example/v1",
                        "api_format": "openai",
                        "models": ["qwen4-max"],
                        "key_env": "ORP_PROVIDER_BANSOS_KEY",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORP_PROVIDER_BANSOS_KEY", "sk-bansos-secret-value-9999")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-value-1111")

    cfg = Settings(
        data_dir=data_dir,
        db_path=db_path,
        openrouter_api_key="sk-or-secret-value-1111",
        ollama_base_url="http://127.0.0.1:11434",
        gateway_api_key="cvsthra_gw_synctest",
    )
    first = provider_pool.sync_provider_accounts(db_path, cfg)
    assert first["synced"] == 3

    # Simulate user overriding priority & adding a manual account
    with db.get_connection(db_path) as conn:
        conn.execute("UPDATE provider_accounts SET priority = 5 WHERE id = 'custom:bansos'")
        provider_pool._upsert_account_row(
            conn,
            account_id="manual:custom",
            provider="custom",
            auth_type="api_key",
            billing_class="free_trial",
            label="Manual",
            priority=1,
            status="active",
            credential_ref="env:MANUAL_KEY",
            source="manual",
            now_iso="2026-12-25T00:00:00+00:00",
        )

    second = provider_pool.sync_provider_accounts(db_path, cfg)
    assert second["synced"] == 3

    accounts = provider_pool.list_provider_accounts_sanitized(db_path)
    ids = [a.id for a in accounts]
    assert len(ids) == 4
    bansos = next(a for a in accounts if a.id == "custom:bansos")
    assert bansos.priority == 5
    assert "sk-bansos-secret-value-9999" not in json.dumps([a.model_dump() for a in accounts])
    assert "sk-or-secret-value-1111" not in json.dumps([a.model_dump() for a in accounts])

    # Verify authenticated API endpoints
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "data_dir", data_dir)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "cvsthra_gw_synctest")
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "sk-or-secret-value-1111")
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434")

    client = TestClient(gateway.app)
    assert client.get("/api/provider-accounts").status_code == 401
    res = client.get(
        "/api/provider-accounts",
        headers={"Authorization": "Bearer cvsthra_gw_synctest"},
    )
    assert res.status_code == 200
    assert "sk-bansos-secret-value-9999" not in res.text
    assert len(res.json()["accounts"]) == 4

    sync_res = client.post(
        "/api/provider-accounts/sync",
        headers={"Authorization": "Bearer cvsthra_gw_synctest"},
    )
    assert sync_res.status_code == 200
    assert sync_res.json()["synced"] == 3
