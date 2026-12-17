"""Tests for outbound secret redaction firewall and Anthropic /v1/messages adapter."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from src import db, gateway, secret_guard


def test_secret_guard_redacts_common_credentials() -> None:
    msgs = [
        {
            "role": "user",
            "content": (
                "Debug this config: sk-or-v1-abcdef1234567890abcdef and "
                "ghp_1234567890abcdefghij123456 and AKIAIOSFODNN7EXAMPLE "
                "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAK\n-----END RSA PRIVATE KEY-----"
            ),
        },
        {
            "role": "user",
            "content": [{"type": "text", "text": "Normal text with no secrets"}],
        },
    ]
    cleaned, count = secret_guard.redact_messages(msgs)
    assert count == 4
    assert "sk-or-v1-" not in cleaned[0]["content"]
    assert "ghp_" not in cleaned[0]["content"]
    assert "AKIA" not in cleaned[0]["content"]
    assert "BEGIN RSA PRIVATE KEY" not in cleaned[0]["content"]
    assert "[REDACTED_SECRET]" in cleaned[0]["content"]
    assert cleaned[1]["content"][0]["text"] == "Normal text with no secrets"


def test_secret_guard_redacts_stateless_github_tokens_without_overmatching() -> None:
    # Synthetic JWT-like token: long enough to exercise realistic stateless-token shape.
    token = (
        "ghs_"
        + ("eyJhbGciOiJub25lIn0.eyJzdWIiOiIxMjM0NTY3ODkwIiwiY2xhaW1zIjoi" * 8)
        + "sig-part_with-mixed_chars123"
    )
    harmless = "Keep this ordinary text: release.v2-beta_build-17 and docs/model-updates.md"

    cleaned_token, token_count = secret_guard.redact_text(token)
    cleaned_harmless, harmless_count = secret_guard.redact_text(harmless)

    assert len(token) > 500
    assert token_count == 1
    assert cleaned_token == "[REDACTED_SECRET]"
    assert harmless_count == 0
    assert cleaned_harmless == harmless


def test_anthropic_messages_non_streaming_and_secret_redaction(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "gateway.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "sk-or-v1-valid-test-key")
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "orp-test-local-key")

    captured_upstream: dict = {}

    async def handler(req: httpx.Request) -> httpx.Response:
        captured_upstream.update(json.loads(req.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "gen-ant-1",
                "model": "anthropic/claude-sonnet-4",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Checked safely.",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": '{"path":"README.md"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.0012},
            },
        )

    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(handler),
        raising=False,
    )
    client = TestClient(gateway.app)

    resp = client.post(
        "/v1/messages",
        headers={"x-api-key": "orp-test-local-key"},
        json={
            "model": "router/coding",
            "max_tokens": 512,
            "system": "You are helpful.",
            "tools": [
                {
                    "name": "read_file",
                    "description": "Read a file",
                    "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
                }
            ],
            "messages": [
                {
                    "role": "user",
                    "content": "My leaked key is ghp_1234567890abcdefghij123456",
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("X-Orp-Secrets-Redacted") == "1"
    # Upstream OpenAI payload must NOT contain leaked secret
    assert "ghp_" not in json.dumps(captured_upstream)
    assert "[REDACTED_SECRET]" in json.dumps(captured_upstream)

    body = resp.json()
    assert body["type"] == "message"
    assert body["stop_reason"] == "tool_use"
    assert body["content"][0] == {"type": "text", "text": "Checked safely."}
    assert body["content"][1]["type"] == "tool_use"
    assert body["content"][1]["name"] == "read_file"
    assert body["content"][1]["input"] == {"path": "README.md"}


def test_anthropic_messages_streaming_sse(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "gateway.db"
    db.init_db(db_path)
    monkeypatch.setattr(gateway.settings, "db_path", db_path)
    monkeypatch.setattr(gateway.settings, "openrouter_api_key", "sk-or-v1-valid-test-key")
    monkeypatch.setattr(gateway.settings, "gateway_api_key", "orp-test-local-key")

    c1 = json.dumps(
        {
            "id": "gen-s1",
            "model": "anthropic/claude-sonnet-4",
            "choices": [{"delta": {"content": "Hello "}}],
        }
    )
    c2 = json.dumps(
        {
            "id": "gen-s1",
            "model": "anthropic/claude-sonnet-4",
            "choices": [{"delta": {"content": "Claude"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.0001},
        }
    )
    sse_chunks = f"data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n".encode("utf-8")

    monkeypatch.setattr(
        gateway.app.state,
        "upstream_transport",
        httpx.MockTransport(lambda req: httpx.Response(200, content=sse_chunks)),
        raising=False,
    )
    client = TestClient(gateway.app)

    resp = client.post(
        "/v1/messages",
        headers={"x-api-key": "orp-test-local-key"},
        json={
            "model": "router/coding",
            "max_tokens": 128,
            "stream": True,
            "messages": [{"role": "user", "content": "Say hi"}],
        },
    )
    assert resp.status_code == 200
    txt = resp.text
    assert "event: message_start" in txt
    assert "event: content_block_delta" in txt
    assert '"text": "Hello "' in txt
    assert '"text": "Claude"' in txt
    assert "event: message_stop" in txt
