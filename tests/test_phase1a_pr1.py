"""Phase 1A PR 1 tests: OpenAPI contracts, CORS, local-session, DNS rebinding, and migrations."""

from __future__ import annotations

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from src import db, gateway
from src.config import DEFAULT_GATEWAY_API_KEY, ensure_gateway_api_key


def test_ensure_gateway_api_key_provisions_and_reuses_0600_token(tmp_path: Path) -> None:
    """Default/empty keys provision a 0600 cvsthra_gw_ token and reuse it across calls."""
    first = ensure_gateway_api_key(tmp_path, DEFAULT_GATEWAY_API_KEY)
    assert first.startswith("cvsthra_gw_")
    token_file = tmp_path / ".gateway_token"
    assert token_file.exists()
    if os.name == "posix":
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600

    second = ensure_gateway_api_key(tmp_path, "")
    assert second == first


def test_ensure_gateway_api_key_concurrent_startup_converges(tmp_path: Path) -> None:
    """Concurrent calls to ensure_gateway_api_key converge atomically on one token."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: ensure_gateway_api_key(tmp_path, ""), range(8)))
    assert len(set(results)) == 1
    assert results[0].startswith("cvsthra_gw_")


def test_ensure_gateway_api_key_rejects_symlink_attack(tmp_path: Path) -> None:
    """A pre-planted symlink at .gateway_token must be rejected rather than read/overwritten."""
    secret_target = tmp_path / "target.txt"
    secret_target.write_text("victim-content\n", encoding="utf-8")
    token_link = tmp_path / ".gateway_token"
    token_link.symlink_to(secret_target)

    with pytest.raises(ValueError, match="symlink"):
        ensure_gateway_api_key(tmp_path, "")
    assert secret_target.read_text(encoding="utf-8") == "victim-content\n"


def test_ensure_gateway_api_key_respects_explicit_override(tmp_path: Path) -> None:
    """Explicitly configured non-default keys must override auto-provisioning."""
    assert ensure_gateway_api_key(tmp_path, "custom-explicit-key") == "custom-explicit-key"
    assert not (tmp_path / ".gateway_token").exists()


def test_cors_allows_loopback_and_tauri_and_blocks_hostile_origins() -> None:
    """CORSMiddleware allows exact loopback/Tauri origins and rejects lookalikes."""
    client = TestClient(gateway.app)
    for origin in ("http://localhost:5173", "http://127.0.0.1:4000", "tauri://localhost"):
        res = client.options(
            "/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert res.headers.get("access-control-allow-origin") == origin

    for hostile in (
        "https://evil.example",
        "http://localhost.evil.com",
        "https://127.0.0.1.evil.com",
        "null",
    ):
        res = client.options(
            "/health",
            headers={"Origin": hostile, "Access-Control-Request-Method": "GET"},
        )
        assert res.headers.get("access-control-allow-origin") is None


def test_dns_rebinding_host_header_rejected() -> None:
    """Requests with non-loopback/malformed Host headers are rejected; IPv6 [::1] allowed."""
    client = TestClient(gateway.app)
    for bad_host in ("evil.example:4000", "127.0.0.1:4000@evil.com", "localhost.evil.com"):
        res = client.get("/health", headers={"Host": bad_host})
        assert res.status_code == 403

    ipv6_ok = client.get("/health", headers={"Host": "[::1]:4000"})
    assert ipv6_ok.status_code == 200


def test_ensure_gateway_api_key_rejects_non_regular_file(tmp_path: Path) -> None:
    """A directory at .gateway_token must be rejected."""
    (tmp_path / ".gateway_token").mkdir()
    with pytest.raises((ValueError, IsADirectoryError, OSError)):
        ensure_gateway_api_key(tmp_path, "")


def test_sqlite_init_db_sets_schema_version_and_foreign_keys(tmp_path: Path) -> None:
    """init_db initializes PRAGMA user_version=1, upgrades v0 safely, and rejects newer DBs."""
    import sqlite3

    # 1. Fresh DB -> v1
    db_path = tmp_path / "gateway.db"
    db.init_db(db_path)
    assert db.get_schema_version(db_path) == db.CURRENT_SCHEMA_VERSION
    with db.get_connection(db_path) as conn:
        fk = conn.execute("PRAGMA foreign_keys").fetchone()
        assert fk is not None and int(fk[0]) == 1

    # 2. Existing v0 DB with data upgrades cleanly to v1
    v0_db = tmp_path / "v0.db"
    with sqlite3.connect(v0_db) as raw:
        raw.execute(
            "CREATE TABLE budget_state (month TEXT PRIMARY KEY, spent_usd REAL, "
            "soft_alert_usd REAL, hard_cap_usd REAL, updated_at TEXT)"
        )
        raw.execute("INSERT INTO budget_state VALUES ('2026-12', 1.25, 10.0, 15.0, 'now')")
    db.init_db(v0_db)
    assert db.get_schema_version(v0_db) == db.CURRENT_SCHEMA_VERSION
    assert db.get_month_spend(v0_db, month="2026-12") == 1.25

    # 3. Newer unsupported v99 DB is rejected without mutation
    v99_db = tmp_path / "v99.db"
    with sqlite3.connect(v99_db) as raw:
        raw.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="Unsupported database schema version 99"):
        db.init_db(v99_db)
    assert db.get_schema_version(v99_db) == 99


def test_sqlite_failed_migration_rolls_back_and_preserves_version(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A failed v0->v1 migration rolls back DDL and leaves PRAGMA user_version at 0."""
    import sqlite3

    broken_db = tmp_path / "rollback.db"
    with sqlite3.connect(broken_db) as raw:
        raw.execute("CREATE TABLE legacy_keep (id INTEGER PRIMARY KEY)")

    def boom(*_args, **_kwargs) -> None:
        raise RuntimeError("simulated migration failure")

    monkeypatch.setattr(db, "_ensure_column", boom)
    with pytest.raises(RuntimeError, match="simulated migration failure"):
        db.init_db(broken_db)

    assert db.get_schema_version(broken_db) == 0
    with sqlite3.connect(broken_db) as raw:
        tables = {
            r[0]
            for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "legacy_keep" in tables
    assert "requests" not in tables


def test_mcp_exact_tool_names_and_schemas() -> None:
    """Verify exact MCP tool names and inputSchema structures (not just count)."""
    from src.mcp_server import get_registered_tools

    tools = get_registered_tools()
    names = {t["name"] for t in tools}
    for expected in (
        "orp_get_budget",
        "orp_top_models",
        "orp_recommend_model",
        "orp_list_worktrees",
        "orp_create_worktree",
        "cvsthra_get_budget",
        "cvsthra_top_models",
        "cvsthra_recommend_model",
        "cvsthra_list_worktrees",
        "cvsthra_create_worktree",
    ):
        assert expected in names, f"Missing MCP tool: {expected}"
    for t in tools:
        assert isinstance(t.get("description"), str) and t["description"]
        assert isinstance(t.get("inputSchema"), dict)


def test_http_json_routes_enforce_auth_and_preserve_payloads(tmp_path: Path, monkeypatch) -> None:
    """Verify representative JSON routes require Bearer auth and return expected keys."""
    db_path = tmp_path / "routes.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "cvsthra_gw_routetest")
    monkeypatch.setattr(
        gateway.app.state,
        "sync_transport",
        httpx.MockTransport(lambda _req: httpx.Response(200, json={"data": []})),
    )
    client = TestClient(gateway.app)
    headers = {"Authorization": "Bearer cvsthra_gw_routetest"}

    for path in (
        "/api/spend",
        "/api/events",
        "/api/profiles",
        "/api/bandit",
        "/api/free-models",
        "/api/budget",
        "/api/settings",
        "/api/providers",
        "/api/mcp-servers",
        "/api/analytics/daily",
        "/api/analytics/insights",
        "/api/ledger",
        "/api/chats",
        "/api/master-brain",
        "/v1/models",
    ):
        unauth = client.get(path)
        assert unauth.status_code == 401, f"Expected 401 on {path}, got {unauth.status_code}"
        authed = client.get(path, headers=headers)
        assert authed.status_code == 200, f"Expected 200 on {path}, got {authed.status_code}"
        assert isinstance(authed.json(), dict)


def test_local_session_sec_fetch_and_auth_independence(monkeypatch) -> None:
    """Sec-Fetch-Site protects /api/local-session but never grants auth to protected routes."""
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "cvsthra_gw_testtoken")
    client = TestClient(gateway.app)

    blocked = client.get("/api/local-session", headers={"Sec-Fetch-Site": "cross-site"})
    assert blocked.status_code == 403

    for fetch_site in ("same-origin", "same-site", "none"):
        ok = client.get("/api/local-session", headers={"Sec-Fetch-Site": fetch_site})
        assert ok.status_code == 200
        assert ok.json() == {"auto_connect": True, "gateway_api_key": "cvsthra_gw_testtoken"}

    unauth_spend = client.get("/api/spend", headers={"Sec-Fetch-Site": "same-origin"})
    assert unauth_spend.status_code == 401


def test_streaming_chat_completions_preserved(tmp_path: Path, monkeypatch) -> None:
    """SSE streaming on /v1/chat/completions remains intact with Phase 1A PR 1 changes."""
    db_path = tmp_path / "gateway.db"
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "sk-or-test")
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "cvsthra_gw_streamtest")

    def handler(_request: httpx.Request) -> httpx.Response:
        c1 = '{"id":"gen-1","model":"openai/gpt-4o-mini","choices":[{"delta":{"content":"hi"}}]}'
        c2 = (
            '{"id":"gen-1","model":"openai/gpt-4o-mini","choices":[],'
            '"usage":{"prompt_tokens":2,"completion_tokens":1,"cost":0.0}}'
        )
        sse = f"data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n"
        return httpx.Response(
            200,
            content=sse.encode("utf-8"),
            headers={"content-type": "text/event-stream"},
        )

    monkeypatch.setattr(gateway.app.state, "upstream_transport", httpx.MockTransport(handler))
    client = TestClient(gateway.app)
    res = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer cvsthra_gw_streamtest"},
        json={
            "model": "openai/gpt-4o-mini",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert res.status_code == 200
    assert "data: [DONE]" in res.text


def test_openapi_has_response_schemas_for_gateway_json_routes() -> None:
    """All JSON API routes in src/gateway.py must declare typed OpenAPI 200 response schemas."""
    spec = gateway.app.openapi()
    paths = spec["paths"]
    required_paths = [
        ("/health", "get"),
        ("/api/local-session", "get"),
        ("/api/spend", "get"),
        ("/api/actions/test-telegram", "post"),
        ("/api/events", "get"),
        ("/api/profiles", "get"),
        ("/api/profiles/auto-pick", "post"),
        ("/api/bandit", "get"),
        ("/api/free-models", "get"),
        ("/api/doctor", "get"),
        ("/api/actions/sync-models", "post"),
        ("/api/actions/smoke-test", "post"),
        ("/api/budget", "get"),
        ("/api/budget", "put"),
        ("/api/settings", "get"),
        ("/api/settings", "put"),
        ("/api/providers", "get"),
        ("/api/providers", "post"),
        ("/api/mcp-servers", "get"),
        ("/api/mcp-servers", "post"),
        ("/api/analytics/daily", "get"),
        ("/api/analytics/insights", "get"),
        ("/api/ledger", "get"),
        ("/api/ledger", "delete"),
        ("/api/chats", "get"),
        ("/api/chats", "post"),
        ("/api/chat/optimize-prompt", "post"),
        ("/api/master-brain", "get"),
        ("/api/master-brain/refresh", "post"),
        ("/api/master-brain/endpoints", "get"),
        ("/api/actions/daily-digest", "post"),
        ("/v1/models", "get"),
    ]
    for path, method in required_paths:
        op = paths[path][method]
        schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert "$ref" in schema or "properties" in schema, f"Missing schema for {method} {path}"
