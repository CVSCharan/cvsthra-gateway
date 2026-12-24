"""Phase 1A PR 1 tests: OpenAPI contracts, CORS, local-session guard, and token provisioning."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from src import gateway
from src.config import DEFAULT_GATEWAY_API_KEY, ensure_gateway_api_key


def test_ensure_gateway_api_key_provisions_and_reuses_0600_token(tmp_path: Path) -> None:
    """Default/empty keys provision a 0600 cvsthra_gw_ token and reuse it across calls."""
    first = ensure_gateway_api_key(tmp_path, DEFAULT_GATEWAY_API_KEY)
    assert first.startswith("cvsthra_gw_")
    token_file = tmp_path / ".gateway_token"
    assert token_file.exists()
    if os.name == "posix":
        mode = stat.S_IMODE(token_file.stat().st_mode)
        assert mode == 0o600

    second = ensure_gateway_api_key(tmp_path, "")
    assert second == first


def test_ensure_gateway_api_key_respects_explicit_override(tmp_path: Path) -> None:
    """Explicitly configured non-default keys must override auto-provisioning."""
    assert ensure_gateway_api_key(tmp_path, "custom-explicit-key") == "custom-explicit-key"
    assert not (tmp_path / ".gateway_token").exists()


def test_cors_allows_loopback_and_tauri_and_blocks_external_origin() -> None:
    """CORSMiddleware allows loopback + Tauri origins and rejects arbitrary origins."""
    client = TestClient(gateway.app)
    for origin in ("http://localhost:5173", "http://127.0.0.1:4000", "tauri://localhost"):
        res = client.options(
            "/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert res.headers.get("access-control-allow-origin") == origin

    evil = client.options(
        "/health",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert evil.headers.get("access-control-allow-origin") is None


def test_local_session_sec_fetch_and_loopback_guards(monkeypatch) -> None:
    """/api/local-session blocks cross-site and allows same-origin/same-site loopback."""
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "cvsthra_gw_testtoken")
    client = TestClient(gateway.app)

    blocked = client.get("/api/local-session", headers={"Sec-Fetch-Site": "cross-site"})
    assert blocked.status_code == 403

    for fetch_site in ("same-origin", "same-site", "none"):
        ok = client.get("/api/local-session", headers={"Sec-Fetch-Site": fetch_site})
        assert ok.status_code == 200
        assert ok.json() == {"auto_connect": True, "gateway_api_key": "cvsthra_gw_testtoken"}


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
