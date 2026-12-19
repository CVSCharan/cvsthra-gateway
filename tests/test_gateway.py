"""Hermetic unit tests for the orp-gateway M1a local gateway."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from src import db, gateway

TEST_TIMEOUT_SECONDS = 5.0


def _request(method: str, path: str, **kwargs) -> httpx.Response:
    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=gateway.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:4000"
        ) as client:
            return await asyncio.wait_for(
                client.request(method, path, **kwargs),
                timeout=TEST_TIMEOUT_SECONDS,
            )

    return asyncio.run(_call())


def test_health_endpoint() -> None:
    resp = _request("GET", "/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["profiles_loaded"] >= 6
    assert data["monthly_cap_usd"] == 15.0


def test_models_requires_auth() -> None:
    resp = _request("GET", "/v1/models")
    assert resp.status_code == 401


def test_models_returns_virtual_profiles() -> None:
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request("GET", "/v1/models", headers=headers)
    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()["data"]}
    assert {
        "router/autocomplete",
        "router/fast",
        "router/plan",
        "router/coding",
        "router/reasoning",
        "router/free",
        "router/auto",
    }.issubset(ids)


def test_resolve_payload_enforces_max_tokens_and_allowed_models() -> None:
    payload, req_model, is_paid, fallbacks = gateway._resolve_payload(
        {
            "model": "router/coding",
            "max_tokens": 99999,
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        }
    )
    assert req_model == "router/coding"
    assert is_paid is True
    assert payload["model"] == "openrouter/auto-code"
    assert payload["max_tokens"] == 4096
    assert payload["stream_options"]["include_usage"] is True
    assert payload["route"] == "fallback"
    assert len(fallbacks) >= 1
    assert any(p.get("id") == "auto-router" for p in payload["plugins"])


def test_static_param_normalization_strips_denied_params() -> None:
    reasoning_payload, _, _, _ = gateway._resolve_payload(
        {
            "model": "router/reasoning",
            "temperature": 0.7,
            "top_p": 0.9,
            "messages": [{"role": "user", "content": "solve"}],
        }
    )
    assert "temperature" not in reasoning_payload
    assert "top_p" not in reasoning_payload

    ac_payload, _, _, _ = gateway._resolve_payload(
        {
            "model": "router/autocomplete",
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
            "tool_choice": "auto",
            "messages": [{"role": "user", "content": "def add("}],
        }
    )
    assert "tools" not in ac_payload
    assert "tool_choice" not in ac_payload


def test_monthly_cap_blocks_paid_routes() -> None:
    db.record_request(
        gateway.settings.db_path,
        role="router/coding",
        model="anthropic/claude-sonnet-5.5",
        cost_usd=15.5,
    )

    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/coding", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 429
    assert "Monthly hard cap reached" in resp.json()["detail"]


def test_soft_alert_buffer_halts_escalation_roles_but_allows_coding() -> None:
    db.record_request(
        gateway.settings.db_path,
        role="router/coding",
        model="anthropic/claude-sonnet-5.5",
        cost_usd=10.5,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ok",
                "model": "anthropic/claude-sonnet-5.5",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.0001},
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}

    for blocked_role in ("router/reasoning", "router/plan"):
        resp = _request(
            "POST",
            "/v1/chat/completions",
            headers=headers,
            json={"model": blocked_role, "messages": [{"role": "user", "content": "think"}]},
        )
        assert resp.status_code == 429
        assert "Soft alert buffer reached" in resp.json()["detail"]

    coding_resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/coding", "messages": [{"role": "user", "content": "code"}]},
    )
    assert coding_resp.status_code == 200


def test_non_streaming_chat_with_mock_upstream_logs_usage() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "model": "anthropic/claude-sonnet-5.5",
                "provider": "Anthropic",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "prompt_tokens_details": {"cached_tokens": 80},
                    "cost": 0.0005,
                },
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {
        "Authorization": f"Bearer {gateway.settings.gateway_api_key}",
        "X-Orp-Session-Id": "sess-42",
        "X-Orp-Repo": "orp-gateway",
        "X-Orp-Mode": "plan",
    }
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/plan", "messages": [{"role": "user", "content": "plan"}]},
    )
    assert resp.status_code == 200
    assert captured_payload["model"] == "anthropic/claude-sonnet-5.5"
    assert "metadata" not in captured_payload
    assert resp.json()["choices"][0]["message"]["content"] == "ok"

    summary = db.get_spend_summary(gateway.settings.db_path)
    assert summary["total_requests"] == 1
    assert summary["total_cached_tokens"] == 80
    assert summary["spent_usd"] == 0.0005


def test_streaming_sse_tool_calls_passthrough_and_include_usage() -> None:
    captured_payload: dict = {}
    chunk_1 = json.dumps(
        {
            "id": "1",
            "model": "anthropic/claude-sonnet-5.5",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "edit_file", "arguments": ""},
                            }
                        ],
                    },
                }
            ],
        }
    )
    chunk_2 = json.dumps(
        {
            "id": "1",
            "model": "anthropic/claude-sonnet-5.5",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [{"index": 0, "function": {"arguments": '{"path":"a.py"}'}}]
                    },
                }
            ],
        }
    )
    chunk_3 = json.dumps(
        {
            "id": "1",
            "model": "anthropic/claude-sonnet-5.5",
            "choices": [],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "cost": 0.0012},
        }
    )
    sse_body = f"data: {chunk_1}\n\ndata: {chunk_2}\n\ndata: {chunk_3}\n\ndata: [DONE]\n\n".encode(
        "utf-8"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_body,
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "router/coding",
            "stream": True,
            "messages": [{"role": "user", "content": "edit a.py"}],
        },
    )
    assert resp.status_code == 200
    assert captured_payload["stream_options"]["include_usage"] is True
    assert "edit_file" in resp.text
    assert '"arguments": "{\\"path\\":\\"a.py\\"}"' in resp.text
    assert "data: [DONE]" in resp.text

    summary = db.get_spend_summary(gateway.settings.db_path)
    assert summary["total_requests"] == 1
    assert summary["total_prompt_tokens"] == 50
    assert summary["total_completion_tokens"] == 20
    assert summary["spent_usd"] == 0.0012


def test_socket_guard_blocks_external_connection() -> None:
    import socket

    with pytest.raises(RuntimeError, match="blocked in tests"):
        socket.getaddrinfo("example.com", 80)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="blocked in tests"):
            sock.connect(("93.184.216.34", 80))
    finally:
        sock.close()


def test_gateway_loop_guard_escalates_once_then_halts_and_logs_events() -> None:
    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_models.append(body["model"])
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-loop",
                "model": body["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.0001},
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {
        "Authorization": f"Bearer {gateway.settings.gateway_api_key}",
        "X-Orp-Session-Id": "loop-sess-1",
    }
    payload = {
        "model": "router/coding",
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "apply_diff", "arguments": '{"file":"x.py"}'}}
                ],
            },
            {"role": "user", "content": "failed again"},
        ],
    }

    r1 = _request("POST", "/v1/chat/completions", headers=headers, json=payload)
    r2 = _request("POST", "/v1/chat/completions", headers=headers, json=payload)
    r3 = _request("POST", "/v1/chat/completions", headers=headers, json=payload)
    r4 = _request("POST", "/v1/chat/completions", headers=headers, json=payload)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 200
    assert r3.headers.get("X-Orp-Loop-Action") == "escalated"
    assert seen_models[-1] == "anthropic/claude-opus-5"
    assert r4.status_code == 429
    assert "Loop detected" in r4.json()["detail"]

    with db.get_connection(gateway.settings.db_path) as conn:
        events = [
            dict(row)
            for row in conn.execute("SELECT action FROM loop_events ORDER BY id").fetchall()
        ]
    assert [e["action"] for e in events] == ["escalated", "halted"]


def test_gateway_loop_guard_halts_instead_of_escalating_in_budget_buffer() -> None:
    db.record_request(
        gateway.settings.db_path,
        role="router/coding",
        model="anthropic/claude-sonnet-5.5",
        cost_usd=10.5,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-ok",
                "model": "openrouter/auto-code",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.0001},
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {
        "Authorization": f"Bearer {gateway.settings.gateway_api_key}",
        "X-Orp-Session-Id": "loop-sess-buf",
    }
    payload = {
        "model": "router/coding",
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "apply_diff", "arguments": '{"file":"y.py"}'}}
                ],
            },
            {"role": "user", "content": "failed"},
        ],
    }

    assert (
        _request("POST", "/v1/chat/completions", headers=headers, json=payload).status_code == 200
    )
    assert (
        _request("POST", "/v1/chat/completions", headers=headers, json=payload).status_code == 200
    )
    r3 = _request("POST", "/v1/chat/completions", headers=headers, json=payload)
    assert r3.status_code == 429
    assert "Loop detected" in r3.json()["detail"]


def test_prompt_caching_injects_cache_control_for_coding_and_plan() -> None:
    coding_payload, _, _, _ = gateway._resolve_payload(
        {
            "model": "router/coding",
            "messages": [
                {"role": "system", "content": "You are a coding agent."},
                {"role": "user", "content": "hi"},
            ],
        }
    )
    sys_msg = coding_payload["messages"][0]
    assert isinstance(sys_msg["content"], list)
    assert sys_msg["content"][0]["cache_control"] == {"type": "ephemeral"}

    fast_payload, _, _, _ = gateway._resolve_payload(
        {
            "model": "router/fast",
            "messages": [
                {"role": "system", "content": "Summarize."},
                {"role": "user", "content": "hi"},
            ],
        }
    )
    assert isinstance(fast_payload["messages"][0]["content"], str)


def test_transient_503_triggers_fallback_and_records_flag() -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        attempts.append(body["model"])
        if len(attempts) == 1:
            return httpx.Response(503, json={"error": {"message": "upstream unavailable"}})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-fb",
                "model": body["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 5, "cost": 0.0002},
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/plan", "messages": [{"role": "user", "content": "plan"}]},
    )
    assert resp.status_code == 200
    assert attempts == ["anthropic/claude-sonnet-5.5", "google/gemini-3.1-pro-preview"]

    with db.get_connection(gateway.settings.db_path) as conn:
        row = conn.execute(
            "SELECT model, fallback_used FROM requests ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["model"] == "google/gemini-3.1-pro-preview"
    assert row["fallback_used"] == 1


def test_coding_and_plan_never_fallback_to_free_models() -> None:
    for role in ("router/coding", "router/plan", "router/reasoning"):
        cfg = gateway.profiles[role]
        assert not cfg.model.endswith(":free")
        assert cfg.model != "openrouter/free"
        for fb in cfg.fallbacks:
            assert not fb.endswith(":free")
            assert fb != "openrouter/free"


def test_streaming_transient_503_triggers_fallback_retry() -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        attempts.append(body["model"])
        if len(attempts) == 1:
            return httpx.Response(503, text="upstream 503")
        c1 = json.dumps(
            {
                "id": "1",
                "model": "google/gemini-3.1-pro-preview",
                "choices": [{"index": 0, "delta": {"content": "hi"}}],
            }
        )
        c2 = json.dumps(
            {
                "id": "1",
                "model": "google/gemini-3.1-pro-preview",
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.0001},
            }
        )
        sse = f"data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n".encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "router/plan",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert resp.status_code == 200
    assert attempts == ["anthropic/claude-sonnet-5.5", "google/gemini-3.1-pro-preview"]
    assert '"content": "hi"' in resp.text

    with db.get_connection(gateway.settings.db_path) as conn:
        row = conn.execute(
            "SELECT model, fallback_used FROM requests ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["model"] == "google/gemini-3.1-pro-preview"
    assert row["fallback_used"] == 1


def test_non_json_upstream_error_returns_clean_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/fast", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 502
    assert "Bad Gateway" in resp.json()["error"]["message"]


def test_free_model_blocks_agentic_tool_workflows() -> None:
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "qwen/qwen3-coder:free",
            "tools": [{"type": "function", "function": {"name": "edit_file"}}],
            "messages": [{"role": "user", "content": "edit file"}],
        },
    )
    assert resp.status_code == 400
    assert "restricted to chat/testing only" in resp.json()["detail"]


def test_router_free_rotates_to_master_brain_fallback_on_429(monkeypatch) -> None:
    monkeypatch.setattr(
        gateway.master_brain,
        "get_master_brain_snapshot",
        lambda _settings: {
            "categories": {
                "free": {
                    "top": [
                        {"id": "google/gemma-4-26b-a4b-it:free", "is_free": True},
                        {"id": "qwen/qwen3-coder:free", "is_free": True},
                    ]
                }
            }
        },
    )
    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_models.append(body["model"])
        if len(seen_models) == 1:
            return httpx.Response(429, json={"error": {"message": "Rate limit exceeded"}})
        return httpx.Response(
            200,
            json={
                "id": "gen-free-fb",
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0},
            },
        )

    monkeypatch.setattr(gateway.app.state, "upstream_transport", httpx.MockTransport(handler))
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={"model": "router/free", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    assert seen_models == ["openrouter/free", "google/gemma-4-26b-a4b-it:free"]


def test_free_data_policy_404_includes_actionable_hint(monkeypatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"message": "No endpoints found matching your data policy"}},
        )

    monkeypatch.setattr(gateway.app.state, "upstream_transport", httpx.MockTransport(handler))
    headers = {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}
    resp = _request(
        "POST",
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "qwen/qwen3-coder:free",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert resp.status_code == 404
    assert "openrouter.ai/settings/privacy" in resp.json()["orp_hint"]
