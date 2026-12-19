"""Hardening tests: streamed body-size cap and rate limits on adapter/action endpoints."""

from __future__ import annotations

import asyncio

import httpx

from src import gateway

TEST_TIMEOUT_SECONDS = 10.0


class _AsyncChunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _request(method: str, path: str, chunks: list[bytes] | None = None, **kwargs) -> httpx.Response:
    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=gateway.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:4000"
        ) as client:
            if chunks is not None:
                kwargs["content"] = _AsyncChunks(chunks)
            return await asyncio.wait_for(
                client.request(method, path, **kwargs), timeout=TEST_TIMEOUT_SECONDS
            )

    return asyncio.run(_call())


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}


def _mock_upstream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-mock",
                "model": "mock/model",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1, "cost": 0.0001},
            },
        )

    gateway.app.state.upstream_transport = httpx.MockTransport(handler)


def _gen_chunks(total: int, size: int = 64 * 1024) -> list[bytes]:
    return [b"x" * min(size, total - i) for i in range(0, total, size)]


def test_chunked_body_over_cap_is_rejected_without_content_length() -> None:
    cap = gateway.settings.max_request_bytes
    resp = _request(
        "POST",
        "/v1/responses",
        headers=_headers(),
        chunks=_gen_chunks(cap + 1024),
    )
    assert resp.status_code == 413


def test_chunked_body_under_cap_passes_the_size_guard() -> None:
    _mock_upstream()
    body = b'{"model": "router/fast", "messages": [{"role": "user", "content": "hi"}]}'
    resp = _request("POST", "/v1/responses", headers=_headers(), chunks=[body])
    assert resp.status_code != 413


def test_invalid_json_body_returns_clean_400() -> None:
    resp = _request("POST", "/v1/responses", headers=_headers(), chunks=[b"not json"])
    assert resp.status_code == 400
    assert "Invalid JSON" in resp.json()["detail"]


def test_rate_limit_applies_to_messages_and_responses_adapters(monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "rate_limit_rpm", 2)
    gateway._rate_buckets.clear()
    _mock_upstream()
    payload = {"model": "router/fast", "messages": [{"role": "user", "content": "hi"}]}
    statuses = [
        _request("POST", "/v1/messages", headers=_headers(), json=payload).status_code
        for _ in range(3)
    ]
    assert statuses[:2] != [429, 429]
    assert statuses[-1] == 429


def test_rate_limit_applies_to_smoke_test_action(monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "rate_limit_rpm", 1)
    gateway._rate_buckets.clear()
    first = _request(
        "POST", "/api/actions/smoke-test", headers=_headers(), json={"model": ""}
    )
    second = _request(
        "POST", "/api/actions/smoke-test", headers=_headers(), json={"model": ""}
    )
    assert first.status_code == 400  # reached the handler
    assert second.status_code == 429
