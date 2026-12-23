"""API-only GenAI OpenTelemetry helpers (Phase 1, non-streaming logical span).

Optional import only: ORP never installs/configures an SDK, provider, or
exporter. Without an embedder-configured SDK every span is a no-op and nothing
is exported, even when ``ORP_OTEL_ENABLED`` is true. Every telemetry call is
individually guarded so tracing can never alter gateway behaviour, mask the
original exception, or leak the ended span as the current span.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

try:
    from opentelemetry import trace
except ImportError:  # pragma: no cover
    trace = None  # type: ignore[assignment]

logger = logging.getLogger("orp-gateway")

TRACER_NAME = "orp-gateway"
OPERATION_NAME = "chat"
PROVIDER_NAME = "openrouter"

_ERROR_RATE_LIMITED = "rate_limited"
_ERROR_UPSTREAM_TRANSIENT = "upstream_transient"
_ERROR_UPSTREAM_SERVER = "upstream_server_error"
_ERROR_UPSTREAM_CLIENT = "upstream_client_error"
_ERROR_TIMEOUT = "timeout"
_ERROR_CONNECT = "connect_error"
_ERROR_TRANSPORT = "transport_error"
_ERROR_CANCELLED = "cancelled"
_ERROR_OTHER = "_OTHER"


def api_available() -> bool:
    return trace is not None


def _valid_int(value: Any) -> int | None:
    """Return a non-negative true int (bool excluded) or None."""
    if type(value) is int and value >= 0:
        return value
    return None


def classify_http_status(status_code: int) -> str:
    if status_code == 429:
        return _ERROR_RATE_LIMITED
    if status_code in {502, 503, 504}:
        return _ERROR_UPSTREAM_TRANSIENT
    if status_code >= 500:
        return _ERROR_UPSTREAM_SERVER
    return _ERROR_UPSTREAM_CLIENT


def classify_transport_error(exc: BaseException) -> str:
    # Order matters: ConnectTimeout subclasses TimeoutException and must map
    # to "timeout", never "connect_error".
    if isinstance(exc, httpx.TimeoutException):
        return _ERROR_TIMEOUT
    if isinstance(exc, httpx.ConnectError):
        return _ERROR_CONNECT
    if isinstance(exc, httpx.HTTPError):
        return _ERROR_TRANSPORT
    return _ERROR_OTHER


def _safe_set(span: Any, key: str, value: Any) -> None:
    try:
        span.set_attribute(key, value)
    except Exception:  # noqa: BLE001 - telemetry must never break requests
        logger.debug("otel set_attribute failed for %s", key, exc_info=True)


def _set_error(span: Any, error_type: str) -> None:
    _safe_set(span, "error.type", error_type)
    try:
        span.set_status(trace.StatusCode.ERROR)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 - telemetry must never break requests
        logger.debug("otel set_status failed", exc_info=True)


def _set_start_attributes(
    span: Any,
    *,
    payload: Mapping[str, Any],
    requested_model: str,
    is_paid: bool,
) -> None:
    _safe_set(span, "gen_ai.operation.name", OPERATION_NAME)
    _safe_set(span, "gen_ai.provider.name", PROVIDER_NAME)
    model = payload.get("model")
    if isinstance(model, str) and model:
        _safe_set(span, "gen_ai.request.model", model)
    max_tokens = _valid_int(payload.get("max_tokens"))
    if max_tokens is not None:
        _safe_set(span, "gen_ai.request.max_tokens", max_tokens)
    choice_count = _valid_int(payload.get("n"))
    if choice_count is not None and choice_count != 1:
        _safe_set(span, "gen_ai.request.choice.count", choice_count)
    _safe_set(span, "cvsthra.requested_model", requested_model)
    _safe_set(span, "cvsthra.is_paid", bool(is_paid))
    _safe_set(span, "orp.requested_model", requested_model)
    _safe_set(span, "orp.is_paid", bool(is_paid))


def _set_end_attributes(span: Any, data: Any) -> None:
    if not isinstance(data, Mapping):
        return
    response_model = data.get("model")
    if isinstance(response_model, str) and response_model:
        _safe_set(span, "gen_ai.response.model", response_model)
    response_id = data.get("id")
    if isinstance(response_id, str) and response_id:
        _safe_set(span, "gen_ai.response.id", response_id)
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        reasons: list[str] = []
        for choice in choices:
            reason = choice.get("finish_reason") if isinstance(choice, Mapping) else None
            reasons.append(reason if isinstance(reason, str) and reason else "error")
        _safe_set(span, "gen_ai.response.finish_reasons", tuple(reasons))
    usage = data.get("usage")
    if not isinstance(usage, Mapping):
        return
    input_tokens = _valid_int(usage.get("prompt_tokens"))
    if input_tokens is not None:
        _safe_set(span, "gen_ai.usage.input_tokens", input_tokens)
    output_tokens = _valid_int(usage.get("completion_tokens"))
    if output_tokens is not None:
        _safe_set(span, "gen_ai.usage.output_tokens", output_tokens)
    prompt_details = usage.get("prompt_tokens_details")
    if isinstance(prompt_details, Mapping):
        cache_read = _valid_int(prompt_details.get("cached_tokens"))
        if cache_read:
            _safe_set(span, "gen_ai.usage.cache_read.input_tokens", cache_read)
        cache_write = _valid_int(prompt_details.get("cache_write_tokens"))
        if cache_write:
            _safe_set(span, "gen_ai.usage.cache_write.input_tokens", cache_write)
    completion_details = usage.get("completion_tokens_details")
    if isinstance(completion_details, Mapping):
        reasoning = _valid_int(completion_details.get("reasoning_tokens"))
        if reasoning:
            _safe_set(span, "gen_ai.usage.reasoning.output_tokens", reasoning)


@asynccontextmanager
async def gen_ai_inference_span(
    *,
    enabled: bool,
    payload: Mapping[str, Any],
    requested_model: str,
    is_paid: bool,
) -> AsyncIterator[Any]:
    """Yield the live span (or None) around one logical non-streaming operation.

    The caller awaits the attempt sequence with the yielded span in scope:
    on a final HTTP response it calls :func:`record_final_response` before the
    block exits. Exceptions escaping the block are classified here (status +
    allowlisted ``error.type`` only), the previous current span is restored,
    the span is ended, and the original exception is re-raised unchanged.
    """
    if not enabled or trace is None:
        yield None
        return

    span_cm: Any = None
    span: Any = None
    try:
        tracer = trace.get_tracer(TRACER_NAME)
        model = payload.get("model")
        span_name = f"chat {model}" if isinstance(model, str) and model else "chat"
        span_cm = tracer.start_as_current_span(
            span_name,
            kind=trace.SpanKind.CLIENT,
            record_exception=False,
            set_status_on_exception=False,
            end_on_exit=False,
        )
        span = span_cm.__enter__()
    except Exception:  # noqa: BLE001 - guarded creation falls back to no-op
        logger.debug("otel span creation failed; continuing uninstrumented", exc_info=True)
        span_cm = None
        span = None

    if span is not None:
        _set_start_attributes(
            span, payload=payload, requested_model=requested_model, is_paid=is_paid
        )

    try:
        yield span
    except asyncio.CancelledError:
        if span is not None:
            _set_error(span, _ERROR_CANCELLED)
        raise
    except httpx.HTTPError as exc:
        if span is not None:
            _set_error(span, classify_transport_error(exc))
        raise
    except Exception:  # noqa: BLE001 - classify then re-raise unchanged
        if span is not None:
            _set_error(span, _ERROR_OTHER)
        raise
    finally:
        if span_cm is not None:
            try:
                # Restore the previous current span without ending the span,
                # recording the exception, or setting status: never pass the
                # live exception into cleanup.
                span_cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001 - telemetry must never break requests
                logger.debug("otel context restoration failed", exc_info=True)
        if span is not None:
            try:
                span.end()
            except Exception:  # noqa: BLE001 - telemetry must never break requests
                logger.debug("otel span.end failed", exc_info=True)


def record_final_response(span: Any, *, status_code: int, data: Any = None) -> None:
    """Apply final-response attributes or allowlisted HTTP error classification."""
    if span is None:
        return
    if status_code >= 400:
        _set_error(span, classify_http_status(status_code))
        return
    _set_end_attributes(span, data)


def startup_log_line(*, enabled: bool, service_name: str) -> str:
    """Single INFO startup line (Section 6); must never raise."""
    try:
        state = "on" if enabled else "off"
        if trace is None:
            return (
                f"OTel API unavailable (opentelemetry-api not importable); "
                f"ORP_OTEL_ENABLED={state} (service={service_name}); "
                f"an external SDK is required for export"
            )
        return (
            f"OTel API available; ORP_OTEL_ENABLED={state} (service={service_name}); "
            f"an external SDK is required for export (ORP installs none)"
        )
    except Exception:  # noqa: BLE001 - startup logging must never raise
        return "OTel startup status unavailable; an external SDK is required for export"


__all__ = [
    "PROVIDER_NAME",
    "api_available",
    "classify_http_status",
    "classify_transport_error",
    "gen_ai_inference_span",
    "record_final_response",
    "startup_log_line",
]
