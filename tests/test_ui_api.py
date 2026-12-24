"""Hermetic tests for M6 embedded Web UI and telemetry API endpoints."""

from __future__ import annotations

import asyncio
import json
import re

import httpx

from src import db, gateway


def _request(method: str, path: str, **kwargs) -> httpx.Response:
    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=gateway.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:4000",
        ) as client:
            return await asyncio.wait_for(client.request(method, path, **kwargs), timeout=5.0)

    return asyncio.run(_call())


def test_web_ui_serves_html() -> None:
    resp = _request("GET", "/")
    assert resp.status_code == 200
    assert "CVSTHRA Gateway" in resp.text
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert "default-src 'self'" in resp.headers.get("content-security-policy", "")
    match = re.search(r'src="(/assets/[^"]+\.js)"', resp.text)
    if match:
        js_resp = _request("GET", match.group(1))
        assert js_resp.status_code == 200
        assert "127.0.0.1:4000" in js_resp.text
        assert "immutable" in js_resp.headers.get("cache-control", "")
    else:
        assert "127.0.0.1:4000/v1" in resp.text


def test_api_endpoints_require_auth() -> None:
    for endpoint in ("/api/spend", "/api/events", "/api/profiles", "/api/doctor"):
        resp = _request("GET", endpoint)
        assert resp.status_code == 401
    assert _request("POST", "/api/actions/sync-models").status_code == 401
    assert _request("POST", "/api/actions/smoke-test", json={"model": "x"}).status_code == 401


def test_local_session_auto_connect_and_cross_site_guard(monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "orp-test-local-key")
    resp = _request("GET", "/api/local-session")
    assert resp.status_code == 200
    assert resp.json()["auto_connect"] is True
    assert resp.json()["gateway_api_key"] == "orp-test-local-key"

    cross = _request("GET", "/api/local-session", headers={"Sec-Fetch-Site": "cross-site"})
    assert cross.status_code == 403

    monkeypatch.setattr(gateway.settings, "gateway_api_key", "local-dev-key-change-me")
    placeholder = _request("GET", "/api/local-session")
    assert placeholder.status_code == 200
    assert placeholder.json() == {"auto_connect": False}


def test_api_spend_events_and_profiles_return_metadata_only() -> None:
    db.record_request(
        gateway.settings.db_path,
        role="router/coding",
        model="anthropic/claude-sonnet-4",
        prompt_tokens=100,
        completion_tokens=25,
        cached_tokens=60,
        cost_usd=0.001,
        session_id="ui-sess",
    )
    db.record_smoke_run(
        gateway.settings.db_path,
        model="anthropic/claude-sonnet-4",
        tool_call_ok=True,
        diff_edit_ok=True,
        json_mode_ok=True,
        reasoning_ok=True,
    )

    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}

    spend = _request("GET", "/api/spend", headers=headers)
    assert spend.status_code == 200
    assert spend.json()["spent_usd"] == 0.001

    events = _request("GET", "/api/events", headers=headers)
    assert events.status_code == 200
    ev_data = events.json()
    assert len(ev_data["requests"]) == 1
    assert "prompt_body" not in ev_data["requests"][0]
    assert len(ev_data["smoke_runs"]) == 1

    profiles = _request("GET", "/api/profiles", headers=headers)
    assert profiles.status_code == 200
    assert "router/coding" in profiles.json()["profiles"]


def test_api_doctor_sync_and_smoke_actions(tmp_path, monkeypatch) -> None:
    from src import sync_models

    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(sync_models, "BASE_DIR", tmp_path)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}

    doc = _request("GET", "/api/doctor", headers=headers)
    assert doc.status_code == 200
    names = {c["name"] for c in doc.json()["checks"]}
    assert {"python>=3.11", "env_file_present", "openrouter_key_set"}.issubset(names)

    live_catalog = [
        {
            "id": "qwen/qwen3-coder:free",
            "context_length": 131072,
            "supported_parameters": ["tools"],
            "pricing": {"prompt": "0", "completion": "0"},
        }
    ]
    gateway.app.state.sync_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": live_catalog})
    )
    sync_resp = _request("POST", "/api/actions/sync-models", headers=headers)
    assert sync_resp.status_code == 200
    assert sync_resp.json()["total_live"] == 1

    def smoke_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        if body.get("tools"):
            msg = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        elif body.get("response_format"):
            msg = {"role": "assistant", "content": '{"status": "ok"}'}
        elif "add instead of subtract" in body["messages"][0]["content"]:
            msg = {"role": "assistant", "content": "def add(a, b): return a + b"}
        else:
            msg = {"role": "assistant", "content": "408"}
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    gateway.app.state.sync_transport = httpx.MockTransport(smoke_handler)
    smoke_resp = _request(
        "POST",
        "/api/actions/smoke-test",
        headers=headers,
        json={"model": "anthropic/claude-sonnet-4"},
    )
    assert smoke_resp.status_code == 200
    assert smoke_resp.json()["passed"] is True
    assert db.has_passed_smoke_run(gateway.settings.db_path, "anthropic/claude-sonnet-4") is True


def test_api_free_models_lists_only_free_sorted_by_context(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "data_dir", tmp_path / "data")
    catalog = [
        {
            "id": "paid/pro",
            "context_length": 200000,
            "pricing": {"prompt": "0.01", "completion": "0.03"},
        },
        {
            "id": "free/small:free",
            "name": "Small Free",
            "context_length": 32768,
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": "free/large:free",
            "name": "Large Free",
            "context_length": 131072,
            "pricing": {"prompt": "0", "completion": "0"},
        },
    ]
    gateway.app.state.sync_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": catalog})
    )
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request("GET", "/api/free-models?refresh=true", headers=headers)
    assert resp.status_code == 200
    ids = [m["id"] for m in resp.json()["models"]]
    assert ids == ["free/large:free", "free/small:free"]
