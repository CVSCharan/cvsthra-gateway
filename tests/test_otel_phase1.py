"""Phase 1 GenAI OTel acceptance tests (docs/otel-phase1-spec.md Rev 7, §7 cases 1-17).

Production code is API-only; the SDK is a mandatory **dev** dependency used
here only to capture spans with an in-memory exporter. Span-capture cases
never skip when the SDK is absent — a missing SDK is an environment failure
(§6). Test 9 is the sole exception: it exercises the default-install
no-SDK posture in a dedicated subprocess.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src import gateway, otel

REPO_ROOT = Path(__file__).resolve().parent.parent
SENTINEL = "OTEL_SENTINEL_SECRET_7f3a9"
SENTINEL_ATTRIBUTE_NAME = "orp-sentinel-attribute-value"


@pytest.fixture(scope="session")
def _otel_exporter_session():
    """Install the global test provider exactly once (OTel providers are set-once).

    FastAPI's native telemetry activates as soon as a real SDK provider exists
    (`NativeTelemetry.enabled()`); its unguarded span calls would collide with
    case 14's failing-setter/failing-end monkeypatches and interpose a span in
    case 17's parentage checks. Phase 1 tests the ORP span in isolation, so
    FastAPI server telemetry is disabled for this session (test-only patch).
    """
    from fastapi.telemetry._asgi import NativeTelemetry

    mp = pytest.MonkeyPatch()
    mp.setattr(NativeTelemetry, "enabled", lambda self: False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    yield exporter
    mp.undo()


@pytest.fixture()
def span_exporter(_otel_exporter_session):
    """Clean span capture + rate buckets for each OTel test."""
    _otel_exporter_session.clear()
    gateway._rate_buckets.clear()
    yield _otel_exporter_session
    _otel_exporter_session.clear()
    gateway._rate_buckets.clear()


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {gateway.settings.gateway_api_key}"}


def _success_body(**overrides) -> dict:
    body = {
        "id": "gen-otel-1",
        "model": "openai/gpt-5",
        "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 40, "cost": 0.0005},
    }
    body.update(overrides)
    return body


def _chat(model: str = "openai/gpt-5", **extra) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": f"hi {SENTINEL} {SENTINEL_ATTRIBUTE_NAME}"}],
    }
    payload.update(extra)
    return payload


def _rows() -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(gateway.settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM requests ORDER BY id").fetchall()
    finally:
        conn.close()


def _attrs(span) -> dict:
    return dict(span.attributes or {})


def _genai_spans(exporter) -> list:
    return [s for s in exporter.get_finished_spans() if s.name.startswith("chat ")]


def _one_span(exporter):
    spans = _genai_spans(exporter)
    assert len(spans) == 1, f"expected exactly one GenAI span, got {len(spans)}"
    return spans[0]


def _assert_no_sentinel(span) -> None:
    blob = json.dumps(
        {
            "attrs": {k: str(v) for k, v in (span.attributes or {}).items()},
            "events": [str(e) for e in span.events],
            "status": str(span.status),
        }
    )
    assert SENTINEL not in blob
    assert SENTINEL_ATTRIBUTE_NAME not in blob
    for key in span.attributes or {}:
        assert not key.startswith("http."), key
        assert "cost" not in key.lower(), key
    assert list(span.events) == []
    assert not span.status.description


def _set_transport(handler, monkeypatch) -> None:
    monkeypatch.setattr(
        gateway.app.state, "upstream_transport", httpx.MockTransport(handler), raising=False
    )


def _post_json(payload: dict) -> httpx.Response:
    client = TestClient(gateway.app)
    return client.post("/v1/chat/completions", headers=_auth(), json=payload)


# ----------------------------------------------------------------------
# Case 1 — Disabled parity
# ----------------------------------------------------------------------


def test_01_disabled_parity_zero_spans(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", False)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "ok"
    assert _genai_spans(span_exporter) == []
    rows = _rows()
    assert len(rows) == 1 and rows[0]["status"] == 200


def test_01_api_missing_parity(monkeypatch) -> None:
    """Helpers no-op when the API import failed (trace is None)."""
    monkeypatch.setattr(otel, "trace", None)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    assert otel.startup_log_line(enabled=True, service_name="x").startswith("OTel API unavailable")


# ----------------------------------------------------------------------
# Case 2 — Logical success span (+ strict-int / choice-count sub-cases)
# ----------------------------------------------------------------------


def test_02_logical_success_span(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)

    spans_at_record: list[int] = []
    real_record = gateway._record_usage

    def _record_spy(**kwargs):
        spans_at_record.append(len(_genai_spans(span_exporter)))
        return real_record(**kwargs)

    monkeypatch.setattr(gateway, "_record_usage", _record_spy)

    resp = _post_json(_chat())
    assert resp.status_code == 200
    assert spans_at_record == [1]  # span closed before _record_usage runs

    span = _one_span(span_exporter)
    assert span.name == "chat openai/gpt-5"
    assert span.kind == trace.SpanKind.CLIENT
    attrs = _attrs(span)
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["gen_ai.provider.name"] == "openrouter"
    assert attrs["gen_ai.request.model"] == "openai/gpt-5"
    assert attrs["gen_ai.request.max_tokens"] == 4096
    assert attrs["gen_ai.response.id"] == "gen-otel-1"
    assert attrs["gen_ai.response.model"] == "openai/gpt-5"
    assert attrs["gen_ai.usage.input_tokens"] == 120
    assert attrs["gen_ai.usage.output_tokens"] == 40
    assert list(attrs["gen_ai.response.finish_reasons"]) == ["stop"]
    assert attrs["orp.requested_model"] == "openai/gpt-5"
    assert attrs["orp.is_paid"] is True
    assert "error.type" not in attrs
    assert "gen_ai.request.choice.count" not in attrs
    assert span.status.status_code == trace.StatusCode.UNSET
    _assert_no_sentinel(span)


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({"n": 3}, 3),
        ({"n": 1}, None),
        ({"n": "3"}, None),
        ({"n": True}, None),
        ({}, None),
    ],
)
def test_02_choice_count_rule(span_exporter, monkeypatch, extra, expected) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)
    resp = _post_json(_chat(**extra))
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    if expected is None:
        assert "gen_ai.request.choice.count" not in attrs
    else:
        assert attrs["gen_ai.request.choice.count"] == expected


@pytest.mark.parametrize("bad_max", ["4096", True, 4096.0])
def test_02_strict_max_tokens_omitted(span_exporter, monkeypatch, bad_max) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)
    resp = _post_json(_chat(max_tokens=bad_max))
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    assert "gen_ai.request.max_tokens" not in attrs


# ----------------------------------------------------------------------
# Case 3 — Transient primary failure + successful retry (Option A)
# ----------------------------------------------------------------------


def test_03_transient_then_retry_success_one_span(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    calls_ns: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls_ns.append(time.time_ns())
        if len(calls_ns) == 1:
            return httpx.Response(503, json={"error": {"message": SENTINEL}})
        return httpx.Response(
            200,
            json=_success_body(
                id="gen-retry-1",
                model="google/gemini-2.5-flash",
                usage={"prompt_tokens": 10, "completion_tokens": 5},
            ),
        )

    _set_transport(handler, monkeypatch)
    resp = _post_json(_chat("router/fast"))
    assert resp.status_code == 200
    assert len(calls_ns) == 2

    span = _one_span(span_exporter)
    attrs = _attrs(span)
    assert span.status.status_code == trace.StatusCode.UNSET
    assert "error.type" not in attrs
    assert attrs["gen_ai.response.id"] == "gen-retry-1"
    assert attrs["gen_ai.response.model"] == "google/gemini-2.5-flash"
    assert attrs["gen_ai.usage.input_tokens"] == 10
    assert span.start_time <= calls_ns[0]
    assert span.end_time >= calls_ns[-1]
    _assert_no_sentinel(span)


# ----------------------------------------------------------------------
# Case 4 — Final failure classification
# ----------------------------------------------------------------------


def test_04_final_failure_classification(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        code = 503 if calls["n"] == 1 else 502
        return httpx.Response(code, json={"id": f"planted-{code}", "error": {"message": SENTINEL}})

    _set_transport(handler, monkeypatch)
    resp = _post_json(_chat("router/fast"))
    assert resp.status_code == 502
    span = _one_span(span_exporter)
    attrs = _attrs(span)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert attrs["error.type"] == "upstream_transient"
    assert "gen_ai.response.id" not in attrs
    _assert_no_sentinel(span)


@pytest.mark.parametrize(
    "status,expected",
    [(500, "upstream_server_error"), (401, "upstream_client_error"), (429, "rate_limited")],
)
def test_04_http_error_mapping(span_exporter, monkeypatch, status, expected) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"id": "planted-id", "error": {"message": SENTINEL}})

    _set_transport(handler, monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == status
    span = _one_span(span_exporter)
    attrs = _attrs(span)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert attrs["error.type"] == expected
    assert "gen_ai.response.id" not in attrs
    _assert_no_sentinel(span)


# ----------------------------------------------------------------------
# Case 5 — Transport exception mapping (ordered)
# ----------------------------------------------------------------------


def test_05_connect_error_mapping(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {SENTINEL}", request=req)

    _set_transport(handler, monkeypatch)
    client = TestClient(gateway.app)
    with pytest.raises(httpx.ConnectError):
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "connect_error"
    assert span.status.status_code == trace.StatusCode.ERROR
    _assert_no_sentinel(span)


def test_05_connect_timeout_is_timeout(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"slow {SENTINEL}", request=req)

    _set_transport(handler, monkeypatch)
    client = TestClient(gateway.app)
    with pytest.raises(httpx.TimeoutException):
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "timeout"
    _assert_no_sentinel(span)


# ----------------------------------------------------------------------
# Case 6 — Missing provider fields omitted, never fabricated
# ----------------------------------------------------------------------


def test_06_missing_fields_omitted(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json={}), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    for key in (
        "gen_ai.response.model",
        "gen_ai.response.id",
        "gen_ai.response.finish_reasons",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
    ):
        assert key not in attrs, key


# ----------------------------------------------------------------------
# Case 7 — Streaming untouched
# ----------------------------------------------------------------------


def test_07_streaming_zero_spans(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    chunk = json.dumps(_success_body())
    sse = f"data: {chunk}\n\ndata: [DONE]\n\n".encode("utf-8")
    _set_transport(lambda req: httpx.Response(200, content=sse), monkeypatch)
    resp = _post_json(_chat("openai/gpt-5", stream=True))
    assert resp.status_code == 200
    assert "[DONE]" in resp.text
    assert _genai_spans(span_exporter) == []


# ----------------------------------------------------------------------
# Case 8 — Adapters share the logical span
# ----------------------------------------------------------------------


def test_08_adapters_share_span(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)
    client = TestClient(gateway.app)

    anthropic = client.post(
        "/v1/messages",
        headers={"x-api-key": gateway.settings.gateway_api_key},
        json={
            "model": "router/coding",
            "max_tokens": 512,
            "messages": [{"role": "user", "content": f"hi {SENTINEL}"}],
        },
    )
    assert anthropic.status_code == 200
    span = _one_span(span_exporter)
    assert _attrs(span)["gen_ai.request.model"] == "openrouter/auto-code"
    _assert_no_sentinel(span)
    span_exporter.clear()

    responses = client.post(
        "/v1/responses",
        headers=_auth(),
        json={"model": "router/coding", "input": "ping"},
    )
    assert responses.status_code == 200
    span = _one_span(span_exporter)
    assert _attrs(span)["gen_ai.request.model"] == "openrouter/auto-code"
    _assert_no_sentinel(span)

    # Streaming adapter variant creates no span.
    span_exporter.clear()
    chunk = json.dumps(_success_body())
    sse = f"data: {chunk}\n\ndata: [DONE]\n\n".encode("utf-8")
    gateway.app.state.upstream_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=sse)
    )
    streamed = client.post(
        "/v1/responses",
        headers=_auth(),
        json={"model": "router/coding", "input": "ping", "stream": True},
    )
    assert streamed.status_code == 200
    assert _genai_spans(span_exporter) == []


# ----------------------------------------------------------------------
# Case 9 — Enabled without SDK (subprocess, no-op parity)
# ----------------------------------------------------------------------


def test_09_enabled_without_sdk_noop_parity() -> None:
    script = r"""
import tempfile
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from opentelemetry import trace

assert type(trace.get_tracer_provider()).__name__ == "ProxyTracerProvider", (
    type(trace.get_tracer_provider())
)

from src import gateway

tmp = Path(tempfile.mkdtemp())
gateway.settings.db_path = tmp / "gateway.db"
gateway.settings.usage_log_path = tmp / "usage.jsonl"
gateway.settings.openrouter_api_key = "sk-or-v1-test-key"
gateway.settings.otel_enabled = True
gateway.settings.otel_service_name = "orp-gateway-test"

def handler(req):
    return httpx.Response(200, json={
        "id": "gen-nosdk-1",
        "model": "openai/gpt-5",
        "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.0},
    })

gateway.app.state.upstream_transport = httpx.MockTransport(handler)

with TestClient(gateway.app) as client:
    resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {gateway.settings.gateway_api_key}"},
        json={"model": "openai/gpt-5", "messages": [{"role": "user", "content": "hi"}]},
    )
assert resp.status_code == 200, resp.text
assert resp.json()["id"] == "gen-nosdk-1"
assert type(trace.get_tracer_provider()).__name__ == "ProxyTracerProvider"
print("CASE9-OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined[-2000:]
    assert "CASE9-OK" in result.stdout
    assert "external SDK is required" in combined


# ----------------------------------------------------------------------
# Case 10 — Cancellation lifecycle
# ----------------------------------------------------------------------


def test_10_cancellation_lifecycle(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    async def _run() -> None:
        started = asyncio.Event()

        async def handler(req: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            return httpx.Response(200, json=_success_body())  # pragma: no cover

        monkeypatch.setattr(
            gateway.app.state, "upstream_transport", httpx.MockTransport(handler), raising=False
        )
        transport = httpx.ASGITransport(app=gateway.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:4000"
        ) as client:
            task = asyncio.create_task(
                client.post("/v1/chat/completions", headers=_auth(), json=_chat())
            )
            await asyncio.wait_for(started.wait(), timeout=5.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(_run())
    span = _one_span(span_exporter)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert _attrs(span)["error.type"] == "cancelled"
    _assert_no_sentinel(span)
    assert _rows() == []


# ----------------------------------------------------------------------
# Case 11 — Unexpected exception lifecycle
# ----------------------------------------------------------------------


def test_11_unexpected_exception_other(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    def handler(req: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"kaboom {SENTINEL}")

    _set_transport(handler, monkeypatch)
    client = TestClient(gateway.app)
    with pytest.raises(RuntimeError):
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    span = _one_span(span_exporter)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert _attrs(span)["error.type"] == "_OTHER"
    _assert_no_sentinel(span)


# ----------------------------------------------------------------------
# Case 12 — Multi-choice finish reasons
# ----------------------------------------------------------------------


def test_12_multi_choice_finish_reasons(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    body = _success_body(
        choices=[
            {"message": {"role": "assistant", "content": "a"}, "finish_reason": "stop"},
            {"message": {"role": "assistant", "content": "b"}, "finish_reason": "length"},
            {"message": {"role": "assistant", "content": "c"}, "finish_reason": "tool_calls"},
        ]
    )
    _set_transport(lambda req: httpx.Response(200, json=body), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    assert list(attrs["gen_ai.response.finish_reasons"]) == ["stop", "length", "tool_calls"]


def test_12_missing_finish_reason_marker(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    body = _success_body(
        choices=[
            {"message": {"role": "assistant", "content": "a"}, "finish_reason": "stop"},
            {"message": {"role": "assistant", "content": "b"}},
            {"message": {"role": "assistant", "content": "c"}, "finish_reason": "tool_calls"},
        ]
    )
    _set_transport(lambda req: httpx.Response(200, json=body), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    assert list(attrs["gen_ai.response.finish_reasons"]) == ["stop", "error", "tool_calls"]


def test_12_absent_choices_omitted(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body(choices=[])), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    assert "gen_ai.response.finish_reasons" not in attrs


# ----------------------------------------------------------------------
# Case 13 — Ollama boundary
# ----------------------------------------------------------------------


def test_13_ollama_boundary(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434/v1")
    ended_before = {"value": False}

    def handler(req: httpx.Request) -> httpx.Response:
        if "11434" in str(req.url):
            ended_before["value"] = len(_genai_spans(span_exporter)) == 1
            return httpx.Response(
                200,
                json={
                    "id": "ollama-1",
                    "model": "qwen2.5-coder:7b",
                    "choices": [{"message": {"role": "assistant", "content": "local ok"}}],
                },
            )
        raise httpx.ConnectError(f"down {SENTINEL}", request=req)

    _set_transport(handler, monkeypatch)
    resp = _post_json(_chat("router/fast"))
    assert resp.status_code == 200
    assert resp.headers.get("X-Orp-Provider") == "ollama-local"
    assert ended_before["value"] is True
    span = _one_span(span_exporter)
    attrs = _attrs(span)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert attrs["error.type"] == "connect_error"
    assert attrs["gen_ai.provider.name"] == "openrouter"
    _assert_no_sentinel(span)
    rows = _rows()
    assert len(rows) == 1 and rows[0]["provider"] == "ollama-local"


def test_13_ollama_boundary_final_5xx(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434/v1")

    def handler(req: httpx.Request) -> httpx.Response:
        if "11434" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "id": "ollama-1",
                    "model": "qwen2.5-coder:7b",
                    "choices": [{"message": {"role": "assistant", "content": "local ok"}}],
                },
            )
        return httpx.Response(503, json={"error": {"message": SENTINEL}})

    _set_transport(handler, monkeypatch)
    resp = _post_json(_chat("router/fast"))
    assert resp.status_code == 200
    assert resp.headers.get("X-Orp-Provider") == "ollama-local"
    span = _one_span(span_exporter)
    attrs = _attrs(span)
    assert span.status.status_code == trace.StatusCode.ERROR
    assert attrs["error.type"] == "upstream_transient"
    _assert_no_sentinel(span)


# ----------------------------------------------------------------------
# Case 14 — No automatic recording; fail-open creation/closure
# ----------------------------------------------------------------------


def test_14_no_auto_exception_event(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    original = httpx.ConnectError(f"boom {SENTINEL}")

    def handler(req: httpx.Request) -> httpx.Response:
        original.__cause__ = RuntimeError(f"cause {SENTINEL}")
        raise original

    _set_transport(handler, monkeypatch)
    client = TestClient(gateway.app)
    with pytest.raises(httpx.ConnectError) as excinfo:
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    assert excinfo.value is original
    span = _one_span(span_exporter)
    assert list(span.events) == []
    assert not span.status.description
    assert _attrs(span)["error.type"] == "connect_error"
    _assert_no_sentinel(span)


def test_14_failing_setters_never_mask(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    original = httpx.ConnectError(f"boom {SENTINEL}")

    def handler(req: httpx.Request) -> httpx.Response:
        raise original

    _set_transport(handler, monkeypatch)

    from opentelemetry.sdk.trace import _Span as SdkSpan

    def _boom(*args, **kwargs):
        raise RuntimeError("setter exploded")

    monkeypatch.setattr(SdkSpan, "set_attribute", _boom)
    monkeypatch.setattr(SdkSpan, "set_status", _boom)
    client = TestClient(gateway.app)
    with pytest.raises(httpx.ConnectError) as excinfo:
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    assert excinfo.value is original


def test_14_failing_end_never_masks(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    original = httpx.ConnectError(f"boom {SENTINEL}")

    def handler(req: httpx.Request) -> httpx.Response:
        raise original

    _set_transport(handler, monkeypatch)

    from opentelemetry.sdk.trace import _Span as SdkSpan

    def _exploding_end(self, end_time=None) -> None:
        raise RuntimeError("end exploded")

    monkeypatch.setattr(SdkSpan, "end", _exploding_end)
    client = TestClient(gateway.app)
    with pytest.raises(httpx.ConnectError) as excinfo:
        client.post("/v1/chat/completions", headers=_auth(), json=_chat())
    assert excinfo.value is original


def test_14_failing_creation_falls_back(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body()), monkeypatch)

    def _exploding_get_tracer(*args, **kwargs):
        raise RuntimeError("tracer exploded")

    monkeypatch.setattr(otel.trace, "get_tracer", _exploding_get_tracer)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    assert _genai_spans(span_exporter) == []


# ----------------------------------------------------------------------
# Case 15 — Usage breakdowns without double-counting
# ----------------------------------------------------------------------


def test_15_usage_breakdowns_no_double_count(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    body = _success_body(
        usage={
            "prompt_tokens": 1000,
            "completion_tokens": 300,
            "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 50},
            "completion_tokens_details": {"reasoning_tokens": 120},
            "cost": 0.01,
        }
    )
    _set_transport(lambda req: httpx.Response(200, json=body), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    assert attrs["gen_ai.usage.input_tokens"] == 1000
    assert attrs["gen_ai.usage.output_tokens"] == 300
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 400
    assert attrs["gen_ai.usage.cache_write.input_tokens"] == 50
    assert attrs["gen_ai.usage.reasoning.output_tokens"] == 120


@pytest.mark.parametrize(
    "usage,absent_keys",
    [
        (
            {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                "completion_tokens_details": {"reasoning_tokens": 0},
            },
            [
                "gen_ai.usage.cache_read.input_tokens",
                "gen_ai.usage.cache_write.input_tokens",
                "gen_ai.usage.reasoning.output_tokens",
            ],
        ),
        (
            {"prompt_tokens": 10, "completion_tokens": 5},
            [
                "gen_ai.usage.cache_read.input_tokens",
                "gen_ai.usage.cache_write.input_tokens",
                "gen_ai.usage.reasoning.output_tokens",
            ],
        ),
        (
            {
                "prompt_tokens": "1000",
                "completion_tokens": True,
                "prompt_tokens_details": {"cached_tokens": "400"},
                "completion_tokens_details": {"reasoning_tokens": True},
            },
            [
                "gen_ai.usage.input_tokens",
                "gen_ai.usage.output_tokens",
                "gen_ai.usage.cache_read.input_tokens",
                "gen_ai.usage.reasoning.output_tokens",
            ],
        ),
    ],
)
def test_15_breakdown_subcases(span_exporter, monkeypatch, usage, absent_keys) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(lambda req: httpx.Response(200, json=_success_body(usage=usage)), monkeypatch)
    resp = _post_json(_chat())
    assert resp.status_code == 200
    attrs = _attrs(_one_span(span_exporter))
    for key in absent_keys:
        assert key not in attrs, key


# ----------------------------------------------------------------------
# Case 16 — Custom-provider exclusion
# ----------------------------------------------------------------------


def test_16_custom_provider_zero_spans(span_exporter, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    data_dir = tmp_path / "data"
    env_path = tmp_path / ".env"
    env_path.write_text("GATEWAY_API_KEY=gw-test\n", encoding="utf-8")
    monkeypatch.setattr(gateway.settings, "data_dir", data_dir)
    monkeypatch.setattr(gateway.app.state, "env_path", env_path, raising=False)

    client = TestClient(gateway.app)
    created = client.post(
        "/api/providers",
        headers=_auth(),
        json={
            "id": "groq",
            "name": "Groq",
            "base_url": "https://api.groq.com/openai/v1",
            "models": ["llama-3.3-70b-versatile"],
            "api_key": "gsk_super_secret_1234567890",
        },
    )
    assert created.status_code == 200

    def _mock_custom(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "groq-1",
                "model": "llama-3.3-70b-versatile",
                "choices": [{"message": {"role": "assistant", "content": "groq ok"}}],
            },
        )

    _set_transport(_mock_custom, monkeypatch)
    resp = client.post(
        "/v1/chat/completions",
        headers=_auth(),
        json={
            "model": "custom:groq/llama-3.3-70b-versatile",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert resp.status_code == 200
    assert _genai_spans(span_exporter) == []
    rows = _rows()
    assert len(rows) == 1


# ----------------------------------------------------------------------
# Case 17 — Context restoration (driven in-task via ASGITransport so
# contextvars stay in one execution context)
# ----------------------------------------------------------------------


def _current_id() -> int:
    return trace.get_current_span().get_span_context().span_id


async def _drive(payload: dict) -> httpx.Response:
    transport = httpx.ASGITransport(app=gateway.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:4000") as client:
        return await asyncio.wait_for(
            client.post("/v1/chat/completions", headers=_auth(), json=payload),
            timeout=5.0,
        )


def test_17_context_restoration_success(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    seen: dict[str, int] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["during"] = _current_id()
        return httpx.Response(200, json=_success_body())

    _set_transport(handler, monkeypatch)

    async def _run() -> tuple[int, int]:
        tracer = trace.get_tracer("orp-test")
        with tracer.start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            resp = await _drive(_chat())
            assert resp.status_code == 200
            assert _current_id() == parent_id
            return parent_id, parent.get_span_context().trace_id

    parent_id, trace_id = asyncio.run(_run())
    span = _one_span(span_exporter)
    assert span.get_span_context().trace_id == trace_id
    assert span.parent is not None and span.parent.span_id == parent_id
    assert seen["during"] == span.get_span_context().span_id
    assert seen["during"] != parent_id


def test_17_context_restoration_retry(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, json={"error": {"message": SENTINEL}})
        return httpx.Response(200, json=_success_body())

    _set_transport(handler, monkeypatch)

    async def _run() -> None:
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            resp = await _drive(_chat("router/fast"))
            assert resp.status_code == 200
            assert _current_id() == parent_id

    asyncio.run(_run())
    span = _one_span(span_exporter)
    assert span.status.status_code == trace.StatusCode.UNSET
    assert "error.type" not in _attrs(span)


def test_17_context_restoration_http_failure(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    _set_transport(
        lambda req: httpx.Response(503, json={"error": {"message": SENTINEL}}), monkeypatch
    )

    async def _run() -> None:
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            resp = await _drive(_chat())
            assert resp.status_code == 503
            assert _current_id() == parent_id

    asyncio.run(_run())
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "upstream_transient"


def test_17_context_restoration_transport_error(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    original = httpx.ConnectError(f"down {SENTINEL}")
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        raise original

    _set_transport(handler, monkeypatch)

    async def _run() -> None:
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            try:
                await _drive(_chat())
            except httpx.ConnectError as exc:
                seen["exc"] = exc
                assert _current_id() == parent_id
            else:  # pragma: no cover
                raise AssertionError("expected ConnectError")

    asyncio.run(_run())
    assert seen["exc"] is original
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "connect_error"


def test_17_context_restoration_unexpected(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    original = RuntimeError(f"kaboom {SENTINEL}")
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        raise original

    _set_transport(handler, monkeypatch)

    async def _run() -> None:
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            try:
                await _drive(_chat())
            except RuntimeError as exc:
                seen["exc"] = exc
                assert _current_id() == parent_id
            else:  # pragma: no cover
                raise AssertionError("expected RuntimeError")

    asyncio.run(_run())
    assert seen["exc"] is original
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "_OTHER"


def test_17_context_restoration_cancellation(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)

    async def _run() -> None:
        started = asyncio.Event()

        async def handler(req: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            return httpx.Response(200, json=_success_body())  # pragma: no cover

        monkeypatch.setattr(
            gateway.app.state, "upstream_transport", httpx.MockTransport(handler), raising=False
        )
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            transport = httpx.ASGITransport(app=gateway.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:4000"
            ) as client:
                task = asyncio.create_task(
                    client.post("/v1/chat/completions", headers=_auth(), json=_chat())
                )
                await asyncio.wait_for(started.wait(), timeout=5.0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert _current_id() == parent_id

    asyncio.run(_run())
    span = _one_span(span_exporter)
    assert _attrs(span)["error.type"] == "cancelled"


def test_17_restoration_before_ollama(span_exporter, monkeypatch) -> None:
    monkeypatch.setattr(gateway.settings, "otel_enabled", True)
    monkeypatch.setattr(gateway.settings, "ollama_base_url", "http://127.0.0.1:11434/v1")
    seen: dict[str, int] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if "11434" in str(req.url):
            seen["during_ollama"] = _current_id()
            return httpx.Response(
                200,
                json={
                    "id": "ollama-1",
                    "model": "qwen2.5-coder:7b",
                    "choices": [{"message": {"role": "assistant", "content": "local ok"}}],
                },
            )
        raise httpx.ConnectError(f"down {SENTINEL}", request=req)

    _set_transport(handler, monkeypatch)

    async def _run() -> int:
        with trace.get_tracer("orp-test").start_as_current_span("ambient-parent") as parent:
            parent_id = parent.get_span_context().span_id
            resp = await _drive(_chat("router/fast"))
            assert resp.status_code == 200
            assert resp.headers.get("X-Orp-Provider") == "ollama-local"
            assert _current_id() == parent_id
            return parent_id

    parent_id = asyncio.run(_run())
    assert seen["during_ollama"] == parent_id
    span = _one_span(span_exporter)
    assert span.get_span_context().span_id != parent_id
    assert seen["during_ollama"] != span.get_span_context().span_id
