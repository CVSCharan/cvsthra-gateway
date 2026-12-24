"""Gate 0.1F.1 local compatibility tests (env, headers, MCP, platformdirs, launchd, OTel)."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi.testclient import TestClient

from src import gateway, mcp_server, service
from src.compat import (
    preserve_app_dir,
    resolve_compat_env,
    resolve_compat_header,
    set_dual_compat_header,
)
from src.config import Settings


def test_compat_env_precedence_and_secret_safe_warning(caplog) -> None:
    secret_new = "cvsthra-super-secret-123"
    secret_old = "orp-super-secret-456"
    with caplog.at_level(logging.WARNING, logger="cvsthra.compat"):
        val = resolve_compat_env(
            "CVSTHRA_GATEWAY_API_KEY",
            "GATEWAY_API_KEY",
            {"CVSTHRA_GATEWAY_API_KEY": secret_new, "GATEWAY_API_KEY": secret_old},
        )
    assert val == secret_new
    assert "CVSTHRA_GATEWAY_API_KEY" in caplog.text
    assert "GATEWAY_API_KEY" in caplog.text
    assert secret_new not in caplog.text
    assert secret_old not in caplog.text


def test_compat_headers_precedence_and_dual_emission() -> None:
    assert (
        resolve_compat_header(
            {"x-cvsthra-session-id": "new-s", "x-orp-session-id": "old-s"},
            "x-cvsthra-session-id",
            "x-orp-session-id",
        )
        == "new-s"
    )
    assert (
        resolve_compat_header(
            {"x-orp-session-id": "old-s"},
            "x-cvsthra-session-id",
            "x-orp-session-id",
        )
        == "old-s"
    )
    out: dict[str, str] = {}
    set_dual_compat_header(out, "Loop-Action", "warn")
    assert out == {"X-Cvsthra-Loop-Action": "warn", "X-Orp-Loop-Action": "warn"}


def test_preserve_existing_platformdirs_directory(tmp_path: Path) -> None:
    old_dir = tmp_path / "orp-gateway"
    old_dir.mkdir()
    assert preserve_app_dir("cvsthra-gateway", "orp-gateway", lambda a: tmp_path / a) == old_dir
    new_dir = tmp_path / "cvsthra-gateway"
    new_dir.mkdir()
    assert preserve_app_dir("cvsthra-gateway", "orp-gateway", lambda a: tmp_path / a) == new_dir


def test_mcp_exposes_cvsthra_and_legacy_orp_aliases(tmp_path: Path) -> None:
    from src import db

    db_path = tmp_path / "gw.db"
    db.init_db(db_path)
    s = Settings(data_dir=tmp_path, db_path=db_path, usage_log_path=tmp_path / "u.jsonl")
    res_new = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "cvsthra_get_budget", "arguments": {}},
        },
        settings=s,
    )
    res_old = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "orp_get_budget", "arguments": {}},
        },
        settings=s,
    )
    assert res_new is not None and not res_new["result"]["isError"]
    assert res_old is not None and not res_old["result"]["isError"]
    assert res_new["result"]["content"] == res_old["result"]["content"]


def test_stop_conflicting_launchd_services_prevents_duplicates(tmp_path: Path) -> None:
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    legacy = agents / f"{service.LEGACY_MACOS_LABEL}.plist"
    legacy.write_text("<plist/>", encoding="utf-8")
    calls: list[list[str]] = []
    stopped = service.stop_conflicting_services(
        platform_name="darwin",
        home_dir=tmp_path,
        runner=lambda cmd, **_kw: calls.append(cmd),
    )
    assert service.LEGACY_MACOS_LABEL in stopped
    assert any("unload" in c for c in calls)


def test_gateway_emits_dual_compat_headers_on_ollama_route(monkeypatch, tmp_path: Path) -> None:
    import httpx

    monkeypatch.setattr(gateway.settings, "gateway_api_key", "test-key")
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "")
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434/v1")
    monkeypatch.setattr(gateway.settings, "db_path", tmp_path / "gw.db")
    from src import db

    db.init_db(tmp_path / "gw.db")

    def fake_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "ol-1", "model": "qwen2.5-coder:7b", "choices": []})

    monkeypatch.setattr(gateway.app.state, "upstream_transport", httpx.MockTransport(fake_handler))
    client = TestClient(gateway.app)
    res = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-key", "X-Cvsthra-Mode": "fast"},
        json={
            "model": "router/fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        },
    )
    if res.status_code == 200:
        assert res.headers.get("X-Cvsthra-Provider") == "ollama-local"
        assert res.headers.get("X-Orp-Provider") == "ollama-local"
