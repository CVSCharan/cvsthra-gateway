# ORP Gateway — GenAI OpenTelemetry Phase 1 (Specification)

> **Status:** IMPLEMENTED (Revision 7 approved) — `feat/gateway-otel-phase1`
> (implementation `28f0591`, docs follow-up `b78cf41`, PR #18 open; CI 5/5 green on `50118345846`; merge/release pending separate approval).
> **Branch:** `feat/gateway-otel-phase1` (from `main` @ `8c2136c`)
> **Scope guardrails:** Phase 13 hardening remains separate backlog. `v0.6.1`
> release history is preserved; the protected uncommitted
> `docs/model-updates.md` change is preserved untouched. This spec proposes
> **non-streaming logical-operation instrumentation only** (Section 3.3).
> **Revision 7 changes (single targeted correction; architecture unchanged
> from Rev 6):** the helper must explicitly restore the previous current
> span — a guarded context-manager `__exit__` (which detaches context
> without ending the span or recording exceptions) alongside the guarded
> `span.end()`, so the ended ORP span can never remain current and
> contaminate subsequent instrumentation (incl. the Ollama fallback).
> New dedicated context-restoration acceptance test 17 (§3.4, §7).

---

## 1. Verified source boundaries (inspection, 2026-12-16)

All inference traffic funnels through `_execute_chat_completion()` in
`src/gateway.py`, which is the single chokepoint behind
`POST /v1/chat/completions`, `POST /v1/messages` (Anthropic adapter), and
`POST /v1/responses` (Responses adapter). Adapters translate request/response
shapes *outside* `_execute_chat_completion()`; the OpenAI-shaped core is shared.

| Boundary | Location | Notes |
|---|---|---|
| Routing/profile resolution | `_resolve_payload()` `src/gateway.py:212` | Sets primary `model`, fallback chain `fallbacks`, `payload["models"]`, `route=fallback`, `provider`, `max_tokens` (profile-capped at 236-238, defaulted 4096 at 273-274), `stream_options.include_usage`. `n` is not normalised here — it survives only if profile allow/deny lists permit |
| Primary (non-streaming) attempt | `src/gateway.py:1583-1604` | `client.post(url, json=payload)` at 1586. On transient status codes (`429/502/503/504`) with fallbacks, one retry with `fallbacks[0]` |
| Fallback retry (non-streaming) | `src/gateway.py:1587-1590` | Second `client.post()` with `fallbacks[0]`, inside the same `_upstream_client()` context. OpenRouter-side `models[]` failover (set at `gateway.py:260`) happens upstream and is invisible here |
| Primary + fallback (streaming) | `src/gateway.py:1660-1734` (`stream_openrouter()`) | `client.stream("POST", ...)`, SSE parsing, finalisation in `finally` (499 on disconnect) |
| Local Ollama fallback | `_forward_to_ollama()` `src/gateway.py:1355` | $0-cost local provider for `router/fast` / `router/autocomplete`; invoked from the `httpx.HTTPError` handler (1591-1604) or the final `>=500` branch (1609-1620) — in both cases **after** the `_upstream_client()` block has exited |
| Custom provider override | `src/gateway.py:1566-1579` | `custom:*` models rewrite `url`/`headers`/`model` after `_resolve_payload()` |
| Usage recording (post-hoc) | `_record_usage()` `src/gateway.py:347`, `_extract_cached_tokens()` `gateway.py:339` | Metadata-only SQLite FinOps (`prompt/completion/cached_tokens`, `cost`, `latency_ms`, `status`, `generation_id`, `fallback_used`). Cached tokens already read from `usage.prompt_tokens_details.cached_tokens` (`gateway.py:341-343`) with a top-level `usage.cached_tokens` fallback (`gateway.py:344`). **This is the existing telemetry seam — OTel must complement, not replace it; cost remains authoritative here** |
| HTTP hardening | `_hardening_middleware` `src/gateway.py:103` | Payload-size limit, RPM rate limit (chat completions only), security headers, request logging |
| Shared client lifecycle | `_lifespan` `src/gateway.py:82`, `_upstream_client()` `src/gateway.py:310` | `httpx.AsyncClient(timeout=120.0)`, injectable `app.state.upstream_transport` for hermetic tests |

**Key structural facts for the design:**

1. There is exactly **one** non-streaming attempt sequence (primary post +
   optional single retry) per logical request (`gateway.py:1586` + `1590`),
   and one streaming call site (`gateway.py:1663`). Phase 1 instruments the
   non-streaming sequence as one logical operation (Section 3.3).
2. The retry at `gateway.py:1587-1590` executes **inside the same
   `_upstream_client()` context** as the primary post, under one logical
   request — the natural scope for a logical-operation span.
3. `_record_usage()` already computes latency, token counts, cost, and
   `fallback_used` from the *final* upstream response — OTel standard
   attributes in Phase 1 must be drawn from that same final response (for
   values the provider actually returned), never estimated (Section 4.2).
4. `_safe_json_error()` (`gateway.py:324`) truncates upstream error bodies to
   500 chars for the *HTTP response to the client*. That does **not** make raw
   upstream text safe for spans (Section 5) — span errors use bounded
   classification only.
5. Custom-provider rewrite (`gateway.py:1566-1579`) happens before the posts;
   span attributes must use the *resolved* URL/model values in scope.
6. Both Ollama trigger paths (exception handler `gateway.py:1591-1604`; final
   `>=500` branch `gateway.py:1609-1620`) run **after** the
   `_upstream_client()` block exits — so a span wrapping only that block
   necessarily ends before any Ollama serving begins (Section 3.3 boundary
   decision).

## 2. Dependency posture (verified) and API-only limitation

Verified live in the project venv (`.venv/lib/python3.13/site-packages/`):
`opentelemetry-api 1.46.1` is **importable** (transitive via FastAPI's
telemetry module) and is **not** declared in `pyproject.toml`;
`opentelemetry-sdk` and `opentelemetry.exporter` are **not installed**
(`importlib.util.find_spec` returns `None` for both). Phase 1 therefore
targets a default install in which the API exists (today transitively; after
implementation, via the declared optional dependency — Section 6) but **no
SDK exists**, making the enabled-but-no-SDK no-op path the default behaviour
to be acceptance-tested (Section 7, case 9).

Also verified live (signature introspection and source inspection of the
installed API):
`Tracer.start_as_current_span(..., record_exception=True,
set_status_on_exception=True, end_on_exit=True, ...)` — all three parameters
**default to `True`**. This is why Section 3.4 mandates passing all three
explicitly as `False` on every span creation (Rev 5 / Rev 6 security
corrections). A "guarded" context manager that still ends the span via the
API's `end_on_exit` default leaves closure unguarded — a faulty provider
could raise from its own `end()` and interfere with exception propagation —
so ORP takes explicit ownership of closure (Section 3.4).

**Boundary of the exception privacy guarantee (Rev 6 clarification).**
Disabling automatic recording protects the spans ORP creates. It does not
— and cannot — guarantee that an embedder-owned **parent** span will not
record the same propagated exception: OpenTelemetry Python documents that
an exception escaping a child span's context may still be recorded by a
parent span configured to do so. ORP deliberately uses the global tracer
and ambient context for correlation; therefore the guarantee in Phase 1 is
precisely:

- ORP-created spans never automatically record exception events.
- ORP never explicitly records exception messages or stack traces.
- An embedder-owned parent span remains governed by the embedder's SDK and
  instrumentation configuration.
- ORP cannot guarantee that external parent spans suppress exception
  recording.

This preserves trace correlation without claiming a privacy guarantee ORP
cannot enforce.

**Explicit limitation — API-only does not mean telemetry is exported:**

- `opentelemetry-api` provides only the instrumentation interface (tracer
  lookup, span creation, attribute/status APIs). It performs **no export**.
- ORP **does not install, initialize, or configure** an SDK, tracer provider,
  span processor, or exporter in Phase 1 — no `TracerProvider` bootstrap, no
  OTLP endpoint, no network egress, no listeners.
- **Without an externally configured SDK, spans are no-ops and nothing is
  exported**, even with `ORP_OTEL_ENABLED=true`. The flag enables *emission
  into the global tracer*; it cannot by itself produce telemetry.
- **With an externally configured SDK** (embedder-installed provider set via
  the standard global provider mechanism), ORP's spans use that global
  provider and are exported according to the embedder's configuration, which
  is entirely outside ORP's code and defaults.
- No-op instrumentation (missing API import, flag off, or no SDK installed)
  **must not change request behaviour** in any observable way: identical
  responses, headers, latency-path structure, `_record_usage` records, and
  exception propagation as the uninstrumented gateway.
- To prevent a silent "enabled but dark" misconfiguration being mistaken for
  working telemetry, the spec requires a **startup log line** (INFO) stating
  whether OTel API import succeeded and whether `ORP_OTEL_ENABLED` is on,
  plus documentation that an SDK is required for export. (Asserting whether a
  non-default global provider is installed is best-effort only and must never
  raise.)

## 3. Design decisions

### 3.1 API-only, optional import

```python
try:
    from opentelemetry import trace
except ImportError:  # pragma: no cover
    trace = None
```

- `src/otel.py` (new, small module) will own the import guard, span helpers,
  attribute constants, and error-classification helpers. `gateway.py` imports
  helpers, never the SDK.
- When `trace is None` or `ORP_OTEL_ENABLED` is false, helpers are no-ops
  returning a null context manager. Gateway behaviour must be **byte-identical**
  with OTel disabled (no attribute side effects, no exceptions — all helper
  bodies guarded).

### 3.2 Span topology and naming (Phase 1)

```
gen_ai.client.inference   (CLIENT span, one per non-streaming logical operation)
```

- **Phase 1 emits only this CLIENT span** around the complete non-streaming
  attempt sequence (primary post + existing single retry if triggered) in
  `_execute_chat_completion`. No SERVER span (middleware stays log-only), no
  streaming spans, no child attempt spans (Section 8), no Ollama or
  custom-provider spans.
- **Span identity (pinned semconv, Section 4.3):** operation
  `gen_ai.client.inference`, kind `CLIENT` (the pinned convention says SHOULD
  be CLIENT; MAY be INTERNAL for local in-caller execution — ORP is a network
  client to the provider, so CLIENT), name `{operation} {request.model}`
  i.e. `chat {model}` (e.g. `chat openai/gpt-5`), using the model actually
  sent on the first (primary) attempt. Required attributes per that version
  are set first, at span start, from values known before any post
  (Section 4.1).
- **Span creation (mandatory, Rev 5/6):** every span is created with
  automatic recording disabled and automatic ending disabled —
  `record_exception=False, set_status_on_exception=False,
  end_on_exit=False` — so ORP fully owns closure inside a guarded `finally`
  (Section 3.4). Error status and `error.type` are then applied manually by
  ORP helpers from the sanitized classification only.
- **OpenRouter path only (Rev 6 guard):** the span is created **iff** the
  request is dispatched to OpenRouter — i.e. `requested_model` does not
  start with `custom:` and the resolved `url` is the OpenRouter
  `…/chat/completions` URL (`gateway.py:1564`), not a custom-provider URL
  (`gateway.py:1566-1579`). Only the OpenRouter path may create this
  `gen_ai.client.inference` span; custom-provider requests create no
  OpenRouter-labelled span (proven by test 16).

### 3.3 Span meaning: logical operation including retry (Option A)

**The Phase 1 span represents the complete logical client inference
operation, per the pinned GenAI convention** — measured from when the client
issues the inference request until the response is fully received or the
operation ends with an error or cancellation. Retry inclusion is **ORP's
deliberate logical-operation boundary** (a documented design choice matching
the gateway's client-visible behaviour and `_record_usage`), **not** an
explicit requirement for non-streaming spans in the pinned convention: in
the tagged `v0.1.0` text, the "include authentication, failed attempts, and
retry backoff" guidance is attached to the streaming
`gen_ai.response.time_to_first_chunk` measurement, not to this span's
duration. The span does **not** represent a single HTTP attempt.

- The span opens before the primary `client.post()` (`gateway.py:1586`) and
  closes after the attempt sequence completes: after the primary response if
  no retry fires, or after the retry response if the existing transient-retry
  block (`gateway.py:1587-1590`) executes. Response-derived attributes are
  set from the **final** response of the sequence (Section 4.2), inside the
  span scope, before `_record_usage()` runs — span lifecycle mirrors the
  existing logical-request structure (including its latency measurement at
  `gateway.py:1605`), so span duration and recorded latency describe the
  same operation.
- **Retry semantics under Option A:**
  - Primary transient failure (429/502/503/504) followed by successful retry
    ⇒ the logical operation **succeeds**: span status UNSET (success),
    **no `error.type`**, response attributes from the retry response. The
    intermediate failed attempt is not separately attributed in Phase 1 (no
    child spans, no attempt events — Section 8). This matches the gateway's
    existing client-visible behaviour and `_record_usage` (which records the
    retry outcome).
  - Primary transient failure followed by retry failure ⇒ operation fails:
    span status ERROR, `error.type` classified from the **final** response
    status (Section 5).
  - Primary non-transient error (no retry) ⇒ operation fails with that
    response's classification.
  - Transport exception on the primary attempt ⇒ operation fails at that
    point (no retry is attempted on exception today —
    `gateway.py:1591-1604`); span carries the transport classification.
  - Exception on the retry post (today: propagates out of the `try` at
    `gateway.py:1584`, since the retry post is inside the same `try`) ⇒
    operation fails with the transport classification of that exception.
  - Cancellation of the attempt sequence ⇒ operation ends cancelled
    (Section 3.4); unexpected non-transport exceptions likewise
    (Section 3.4).
- **Ollama boundary decision (explicit):** when the upstream operation fails
  and the gateway subsequently serves the request from local Ollama
  (`_forward_to_ollama`, `gateway.py:1355`), **the GenAI span ends at the
  upstream failure and does not cover the Ollama serving**. Mechanically
  this is forced by the existing structure (fact 6, Section 1): in the
  exception path the span context exits as the `httpx.HTTPError` propagates
  into the handler at `gateway.py:1591`, before `_forward_to_ollama` is
  invoked; in the final-`>=500` path the span closes at the end of the
  `_upstream_client()` block, before the branch at `gateway.py:1609-1620`
  executes. Semantically: the pinned span is a logical client call to **one**
  model/service; Ollama is a different provider (local `qwen2.5-coder:7b`,
  `provider="ollama-local"` in SQLite) from the OpenRouter operation the span
  describes (`gen_ai.provider.name=openrouter`). Extending the span across
  both would misattribute the Ollama response to the OpenRouter operation
  and mix two providers in one span. Consequences, accepted and tested
  (Section 7, case 13): the span records the upstream failure (ERROR +
  classification) even when the client ultimately receives a successful
  Ollama response; SQLite remains the record of the Ollama serving
  (`provider="ollama-local"`, $0). A future slice may add a separate Ollama
  span (Section 8) — Phase 1 does not.
- **No fallback attribution is invented.** The span records `request.model`
  (first attempt's dispatched model) and `response.model` (provider-reported,
  final response) faithfully; if a fallback served the response, the two
  differ and the span simply shows both. No `orp.fallback_used`, no attempt
  count, no retry marker in Phase 1. `_record_usage`'s SQLite
  `fallback_used` (`gateway.py:377`) remains the only fallback signal, and
  it stays in SQLite.
- **Rejected alternative (Option B, recorded for the audit trail):**
  instrumenting the primary POST as an HTTP-client attempt span under HTTP
  semconv. Rejected because ORP's primary telemetry need is inference-level
  visibility (model, tokens, finish reasons), and Option A provides it with
  one span and no semantic stretching. Option B remains available to a future
  slice if per-attempt visibility is wanted, alongside (not instead of) the
  logical span.

```python
async with _upstream_client() as client:
    with gen_ai_chat_span(...) as span:  # logical operation (or no-op)
        resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code in _TRANSIENT_STATUS_CODES and fallbacks:
            ...  # existing retry, INSIDE the span (logical op continues)
        # final-response attributes set here from `resp`, before span closes
    # span explicitly ended (guarded) in the helper's finally;
    # _record_usage, Ollama-forward branches etc. run after, unchanged
```

The helper is a no-op (attempt sequence runs uninstrumented) when OTel is
disabled, the API import failed, **or the request is a custom-provider
request** (Section 3.2 guard) — in all cases gateway behaviour is unchanged.

### 3.4 Error, cancellation, and exception handling

**Raw upstream error messages are never put into spans.** Truncation is not a
privacy guarantee: provider error bodies can echo request content, tokens, or
internal detail. `_safe_json_error()`'s 500-char truncation remains only for
the client-facing HTTP response body, exactly as today.

**No automatic exception recording (security requirement).**
`opentelemetry-api` defaults `record_exception=True`,
`set_status_on_exception=True`, and `end_on_exit=True` (verified live,
Section 2): with those defaults, an exception escaping
`start_as_current_span()` would automatically add an exception event (type,
message, stacktrace) and an ERROR status with a derived description —
directly violating the no-raw-exception rule above, even though ORP code
never calls `record_exception` itself. And `end_on_exit=True` would make
the context manager invoke `span.end()` itself on exit — an invocation ORP
cannot guard, through which a faulty provider could interfere with
exception propagation. Phase 1 therefore creates every span with all three
disabled, owns closure explicitly, guards tracer acquisition and span
creation (which can fail before the context manager is even entered), and
applies error state manually:

**Context restoration (Rev 7 — the Rev 6 sketch's missing half).**
`start_as_current_span()` does two separable things: (1) it makes the new
span current, and (2) its `__exit__` restores the previous current span by
detaching the context token. Setting `end_on_exit=False` disables only the
automatic `span.end()` on exit — it does **not** disable context
restoration, which lives in `use_span.__exit__`'s inner `finally`
(`context_api.detach(token)`, verified in the installed 1.46.1 source).
The Rev 6 sketch called `__enter__()` but never `__exit__()`, so the ended
ORP span would remain current afterwards — contaminating later
instrumentation and parent/child relationships, including around the
Ollama fallback. The helper therefore performs **both** cleanups explicitly
and independently guarded: `span.end()` (ends the span) and
`span_cm.__exit__(None, None, None)` (restores the previous current span;
with `record_exception=False, set_status_on_exception=False,
end_on_exit=False` it records nothing, sets no status, and does not end
again). `__exit__` is always called with `(None, None, None)` — never with
the live exception — so the `use_span` exception handler (which would
record the exception on the span and, per the API's own source comment,
propagate recording to parent spans) is never triggered by ORP's cleanup;
error classification is applied manually from the allowlist instead. An
equivalent alternative (`tracer.start_span()` + explicit
`trace.use_span(span, end_on_exit=False, record_exception=False,
set_status_on_exception=False)` with the same guarded detach/end) is
acceptable if it preserves every property above; the `with`-statement form
plus explicit guarded cleanup below is the reference sketch. Restoration
happens in the same `finally` as closure — i.e. **before** control returns
to any code below the span (including the Ollama forward) — and a missing
span (acquisition/creation failure) skips both cleanups, which is correct
because nothing was attached.

```python
# helper sketch (src/otel.py) — every telemetry call individually guarded
try:
    tracer = trace.get_tracer(...)  # guarded
except Exception:  # -> no-op fallback
    tracer = None
span = None
span_cm = None
try:
    if tracer is not None:
        span_cm = tracer.start_as_current_span(  # guarded creation
            name,
            kind=SpanKind.CLIENT,
            record_exception=False,
            set_status_on_exception=False,
            end_on_exit=False,
        )
        span = span_cm.__enter__()
except Exception:  # debug-log; span=None
    span, span_cm = None, None
try:
    ...  # attempt sequence; on failure:
    #   span.set_attribute("error.type", <allowlisted>)   # each guarded
    #   span.set_status(StatusCode.ERROR)                 # no description
except asyncio.CancelledError:
    ...  # guarded classification (error.type=cancelled); bare raise
except Exception:
    ...  # guarded classification (_OTHER / transport mapping); bare raise
finally:
    if span_cm is not None:
        try:
            span_cm.__exit__(None, None, None)  # restore previous
            # current span
        except Exception:  # debug-log; swallow
            pass
    if span is not None:
        try:
            span.end()  # guarded closure
        except Exception:  # debug-log; swallow
            pass
```

- `record_exception=False` ⇒ **no exception event is ever added to an
  ORP-created span** (proven by test 14 asserting the span's event list is
  empty, not merely that a sentinel string is absent from attributes). The
  guarantee covers ORP-created spans only — embedder-owned parent spans are
  governed by the embedder's configuration (Section 2 boundary).
- `set_status_on_exception=False` ⇒ the context manager never sets status
  itself; ORP helpers set `StatusCode.ERROR` with **no description**
  (Section 5) only for classified logical-operation failures.
- `end_on_exit=False` ⇒ the API never ends the span implicitly; ORP ends it
  explicitly in `finally`, and that explicit `span.end()` is itself
  guarded (test 14 extended to a failing `end()`).
- **Context restoration (Rev 7):** `__exit__` restores the previous current
  span and must run on every path the span was entered — success, HTTP
  failure, transport exception, cancellation, unexpected exception — before
  any code below the span executes (so the Ollama fallback runs with the
  pre-span current span restored). `__exit__` never ends the span
  (`end_on_exit=False`) and never records the exception
  (`record_exception`/`set_status_on_exception=False`, called with
  `(None, None, None)`); `span.end()` after restore is idempotent-safe
  (ending an already-ended span is a no-op in the API) but the flags above
  mean exit never ends it first. A successful `span.end()` alone does not
  prove restoration — test 17 asserts the current-span identity directly.
- **Fail-open under exceptions (complete):** tracer acquisition, span
  creation, `__enter__`, every `set_attribute`/`set_status` on the exception
  path, `__exit__` (context restoration), and `span.end()` are **each
  individually guarded**; any telemetry failure is swallowed (debug-logged)
  and must **never mask, replace, or chain over** the original application
  exception. The bare `raise` re-raises the original exception object
  unchanged (proven by test 14 identity checks, including the
  failing-`end()` sub-case). If acquisition or creation fails before the
  attempt sequence begins, the helper falls back to a no-op (no `__enter__`
  succeeded, so there is nothing to restore or end) and the sequence runs
  uninstrumented — never aborted. The helper catches `CancelledError` and
  `Exception` separately (ordering matters — Section 5), records the
  classification if the span is live, and re-raises. Non-`Exception`
  `BaseException`s other than `CancelledError` (e.g. `KeyboardInterrupt`)
  are not intercepted: the span's context is restored and the span ended via
  the guarded `finally` with no status set, and the exception propagates
  untouched.

Span error representation is **bounded classification only**, applied to the
**final** outcome of the logical operation (Section 3.3):

- **HTTP error outcome (final response ≥400):**
  - `error.type` set from a small closed allowlist (Section 5):
    `rate_limited` (429), `upstream_transient` (502/503/504),
    `upstream_server_error` (other 5xx), `upstream_client_error` (other 4xx).
    Classification keys off the **final** response status (post-retry).
  - Span status `ERROR` (set manually, no description). **No status
    description text** of any kind is derived from the upstream body.
  - The pinned convention's selection rule is followed: if a well-known value
    applies it MUST be used, otherwise a custom value MAY be used; anything
    unclassifiable collapses to the semconv fallback `_OTHER`, never to
    provider-controlled text. (ORP's allowlisted values are its custom values
    on the standard `error.type` key.)
- **Transport exception (`httpx.HTTPError`) at any point in the sequence:**
  - `error.type` from the exception *class category* only, via the ordered
    mapping in Section 5: `httpx.TimeoutException` (including its subclasses
    `ConnectTimeout`, `ReadTimeout`, `WriteTimeout`, `PoolTimeout`) ⇒
    `timeout`, checked **first**; then `httpx.ConnectError` ⇒
    `connect_error`; any other `httpx.HTTPError` ⇒ `transport_error`. Never
    `str(exc)`, never `record_exception` with the live exception object,
    since its message/args may embed URL or payload-adjacent detail. Phase 1
    does not call `record_exception` in any form; adding it later requires a
    separate sanitisation decision.
  - Span status `ERROR` (manual, no description).
- **Cancellation (`asyncio.CancelledError`) during the attempt sequence:**
  the span records status `ERROR`, `error.type=cancelled` (ORP custom value
  on the standard key — the pinned table defines no well-known cancellation
  value, and its selection rule permits a custom low-cardinality identifier;
  documented here per the pinned "document the list of errors" guidance),
  no description, and **re-raises unchanged**. The context manager must catch
  `CancelledError` explicitly — since Python 3.8 it derives from
  `BaseException`, not `Exception`, so an `except Exception` handler would
  miss it. Cancellation today is not caught by `except httpx.HTTPError`
  (`gateway.py:1591`) and propagates with no usage record; Phase 1 preserves
  that exactly (no Ollama forward, no `_record_usage` on this path).
  Cancellation occurring after the span has closed (e.g. during a subsequent
  Ollama forward) is outside Phase 1 scope (Section 8).
- **Unexpected exceptions (any other `Exception` escaping the span scope):**
  status `ERROR`, `error.type=_OTHER` (the pinned fallback value), no
  message capture, re-raise unchanged. Today such exceptions (e.g. a
  transport raising `RuntimeError`) are not caught by `except
  httpx.HTTPError`, do not trigger the Ollama forward, and propagate to
  FastAPI's error handling; Phase 1 preserves that.
- **Mechanical ordering (all exception paths):** the span context manager
  records its classification, closes the span, and re-raises, so existing
  handling below the span (cooldown recording, Ollama forward for
  `router/fast`/`router/autocomplete`, or re-raise at `gateway.py:1604`,
  and the `>=500` Ollama branch at `1614-1620`) runs **byte-identically** to
  today. The span never swallows, converts, or alters exceptions.
- **Timeout:** the shared client timeout remains `120.0s`
  (`_upstream_client`, `gateway.py:313`). No new timeout semantics in Phase 1;
  a timeout surfaces as the `timeout` transport classification above, and per
  the pinned convention the span duration includes attempt/backoff time.
- Span status on success: `UNSET` (default). Span status descriptions are
  **never set** (Rev 5 refinement — `error.type` carries the classification).
  Span errors never alter gateway control flow.

## 4. Attributes — provenance, lifecycle, and pinned semconv

Attributes are split into **standard GenAI** (Section 4.1/4.2, pinned
convention) and **ORP-specific** (Section 4.1b). Cost is **not** a standard
GenAI attribute in the pinned convention and is **not** emitted on spans in
Phase 1 (Section 4.2 note). HTTP-semconv `http.*` attributes are **not**
emitted on this span (Sections 4.2, 8).

### 4.1 Standard attributes set at span start (known before any post)

From values already resolved in `_execute_chat_completion` at the post site.
Required attributes per the pinned convention are set unconditionally here.

| Attribute | Type | Requirement (pinned) | Source (exact code value) |
|---|---|---|---|
| `gen_ai.operation.name` | string | Required | Constant `chat` |
| `gen_ai.provider.name` | string | Required | `openrouter` — constant, set **only** on the OpenRouter path (Section 3.2 guard: no span is created for `custom:*` requests, so this value can never mislabel a custom provider). Per the pinned convention this is best-knowledge provider identity and may differ from the actual upstream serving provider behind an intermediary; that caveat is accepted and documented here |
| `gen_ai.request.model` | string | Conditionally Required (when available) | `payload["model"]` — the exact model in the JSON body of the **first** attempt (after `_resolve_payload` cooldown prioritisation and any in-scope rewrite). This is the actual model sent to the provider; the retry's model is not recorded (no fallback attribution, Section 3.3) |
| `gen_ai.request.max_tokens` | int | Recommended | `payload["max_tokens"]` — the value actually dispatched in the first-attempt JSON body (profile-capped at `gateway.py:236-238` or defaulted to 4096 at `gateway.py:273-274`). **Strictly validated** (Section 4.2 integer rule): set only when the dispatched value is a true `int` (bool excluded); never coerced from strings/floats, never fabricated |
| `gen_ai.request.choice.count` | int | Conditionally Required — set when available in the request and `!= 1` | `payload["n"]` — the `n` surviving `_resolve_payload` normalisation (absent for most profiles/requests). **Strictly validated** (Section 4.2 integer rule). Set **iff** present, a true `int`, and `!= 1`; omitted when absent, non-int, or `== 1`, per the pinned condition |

### 4.1b ORP-specific attributes set at span start

| Attribute | Type | Source (exact code value) | Set when |
|---|---|---|---|
| `orp.requested_model` | string | `requested_model` returned by `_resolve_payload` (virtual `router/*` or raw client name) | Always |
| `orp.is_paid` | bool | `is_paid` returned by `_resolve_payload` | Always |

### 4.2 Standard attributes set at span end (final response only)

Set **inside the span scope, from the final response of the attempt
sequence** (post-retry `resp`), before the span ends. Every value is copied
verbatim from the provider response; nothing is estimated, derived, or
inferred. If a value is absent or fails validation, the attribute is
**omitted** (never defaulted to `0`/`""`, never coerced into apparent
validity).

**Strict integer rule (Rev 5):** an integer attribute is set only when the
source value is a true `int` (`type(v) is int`, which excludes `bool` —
`True`/`False` must never masquerade as token counts) and `v >= 0`. Strings
(`"4096"`), floats (`4096.0`), and booleans are rejected (attribute omitted),
not converted. This applies to `gen_ai.request.max_tokens`,
`gen_ai.request.choice.count`, and every `gen_ai.usage.*` value. (The
gateway's own SQLite path coerces with `int(...)` at `gateway.py:361-363` —
that behaviour is unchanged; spans deliberately hold a stricter line because
an omitted attribute is honest where a coerced one would be a fabrication
risk.)

| Attribute | Type | Requirement (pinned) | Source (exact response field of final response) | Set when |
|---|---|---|---|---|
| `gen_ai.response.model` | string | Recommended | `data["model"]` | Only on 2xx and only if present |
| `gen_ai.response.id` | string | Recommended | `data["id"]` | **Success only (Rev 5):** only on a 2xx final response and only if present — never copied from an upstream error body |
| `gen_ai.response.finish_reasons` | string[] | Recommended | One entry per returned choice, in returned order: `data["choices"][i]["finish_reason"]` — **all** choices covered, not only `[0]` (see position rule below) | Only on 2xx when `choices` is a non-empty list |
| `gen_ai.usage.input_tokens` | int | Recommended | `data["usage"]["prompt_tokens"]` — the provider's **total** prompt tokens | Only on 2xx, only if present and strictly valid |
| `gen_ai.usage.output_tokens` | int | Recommended | `data["usage"]["completion_tokens"]` — the provider's **total** completion tokens | Only on 2xx, only if present and strictly valid |
| `gen_ai.usage.cache_read.input_tokens` | int | Recommended (when available and non-zero) | `data["usage"]["prompt_tokens_details"]["cached_tokens"]` | Only on 2xx, only if present, strictly valid, and `!= 0` |
| `gen_ai.usage.cache_write.input_tokens` | int | Recommended (when available and non-zero) | `data["usage"]["prompt_tokens_details"]["cache_write_tokens"]` | Only on 2xx, only if present, strictly valid, and `!= 0` |
| `gen_ai.usage.reasoning.output_tokens` | int | Recommended (when available and non-zero) | `data["usage"]["completion_tokens_details"]["reasoning_tokens"]` | Only on 2xx, only if present, strictly valid, and `!= 0` |
| `error.type` | string | Conditionally Required on error | Closed allowlist, Section 5 | Only when the logical operation fails |

> The six `gen_ai.usage.*` rows above distinguish **totals** (always
> provider-reported, never adjusted) from **breakdowns** (subsets of those
> totals, per the pinned "when available and non-zero" requirement).
> `prompt_tokens_details` / `completion_tokens_details` are the OpenAI-shaped
> usage-detail objects OpenRouter returns in chat-completion responses; the
> gateway already reads `cached_tokens` from the former for SQLite
> (`_extract_cached_tokens`, `gateway.py:339-344`).

**`gen_ai.response.finish_reasons` position rule (pinned):** values
correspond to generations in the same order as the returned choices, one
entry per choice. For each returned choice: use its `finish_reason` verbatim
when it is a non-empty string; otherwise — the reason was expected but not
received (missing key, `null`, non-string) — report the pinned marker
`"error"` for that position instead of omitting the position (the pinned
guidance for generations that ended abnormally: failed, cancelled, or ended
before the final event; `"error"` indicates abnormal termination whether
provider-reported or instrumentation-inferred). If `choices` itself is
absent, not a list, or empty, the attribute is omitted entirely (there are
no positions to report). No truncation: the array length equals the returned
choice count exactly (the response body is already fully buffered by
`resp.json()` today, so this adds no new unbounded-memory surface).

**Explicit non-inference rules:**

- **Token counts are actual provider-reported usage only.** Missing usage ⇒
  attributes omitted. Spans must not fabricate zeros; the zero-default in
  `_record_usage` is a SQLite-only behaviour and is not mirrored on spans.
- **Breakdowns never alter totals (no double-counting).** Cached-read,
  cache-write, and reasoning tokens are subsets of the provider-reported
  `prompt_tokens` / `completion_tokens` totals: `gen_ai.usage.input_tokens`
  remains exactly `prompt_tokens` and `gen_ai.usage.output_tokens` exactly
  `completion_tokens`. Breakdown attributes are reported alongside — never
  added to, subtracted from, or reconciled against — the totals. If a
  provider returns breakdowns inconsistent with its totals, both are recorded
  verbatim as returned; ORP does not "fix" arithmetic (test 15).
- **`gen_ai.response.id` is success-only (Rev 5).** It is the standard name
  for the provider response identifier (Rev 2's `orp.generation_id` is
  superseded), set from `data["id"]` **only when the final response is 2xx**
  — the same point at which SQLite records `generation_id`
  (`data.get("id")`, `gateway.py:1644`). Error bodies may carry `id`-shaped
  fields that are not generation identifiers; spans never copy them.
- **`gen_ai.response.model` divergence is observable, not interpreted:** if
  OpenRouter `models[]` failover or the gateway retry changed the serving
  model, `response.model` will differ from `request.model`. The span records
  both faithfully and draws no conclusion (Section 3.3).
- **No `http.*` attributes on this span.** Core HTTP semconv attributes
  describe a single HTTP request/response pair; this span covers one or two
  attempts (plus any provider-internal retries invisible to ORP), so a lone
  `http.response.status_code` would be ambiguous about which attempt it
  describes even when labelled "final". Outcome visibility is provided by
  span status + bounded `error.type` classification, and per-attempt status
  codes remain in SQLite (`status` column). `http.*` belongs on per-attempt
  HTTP spans if/when Option B (Section 3.3) is ever adopted — not here.
- **Cost stays off spans in Phase 1.** Cost is not a standard GenAI attribute
  in the pinned convention; the authoritative cost record remains the SQLite
  FinOps ledger (`_record_usage`, `gateway.py:364`). If a future slice
  exposes cost on spans it must use a documented `orp.*` attribute and must
  distinguish provider-reported cost from any computed/estimated cost.
  (Rev 2's `orp.cost_usd` span attribute is withdrawn.)
- **No `orp.fallback_used`.** Not inferable consistently at span level
  (upstream `models[]` failover is invisible; retry visibility is a
  gateway-internal detail Phase 1 deliberately does not publish). SQLite
  `fallback_used` (`gateway.py:377`) is unchanged.
- **No tag-derived attributes.** `session_id`/`task_id`/`repo`/`mode` from
  `_extract_tags()` are FinOps SQLite tags, not span attributes (unbounded
  cardinality, potentially identifying). Not copied in Phase 1 (Section 8).

### 4.3 Pinned semantic conventions (corrected)

| Component | Pin |
|---|---|
| GenAI conventions | `open-telemetry/semantic-conventions-genai@v0.1.0` (first standalone release; Development status — a pinned development convention, not a stable contract) |
| Core conventions | `open-telemetry/semantic-conventions@v1.45.0` (the GenAI release depends on this core version) |

- The normative reference for the span contract is the **tagged**
  `client-inference.md` at GenAI `v0.1.0` (`gen_ai.client.inference` span),
  not the moving `main` branch. Rev 2's single pin "`v1.45.0`" conflated the
  core version with the GenAI version and is corrected here.
- Attribute names/types above follow that pinned pair exactly, including:
  `gen_ai.provider.name` (not `gen_ai.system`),
  `gen_ai.response.finish_reasons` (string array aligned to choices, not
  singular `finish_reason`), `gen_ai.usage.input_tokens` / `output_tokens`
  (not `prompt_tokens`/`completion_tokens`) plus the breakdown attributes
  `gen_ai.usage.cache_read.input_tokens`,
  `gen_ai.usage.cache_write.input_tokens`,
  `gen_ai.usage.reasoning.output_tokens` (Recommended when available and
  non-zero), `gen_ai.response.id`, `gen_ai.request.max_tokens`
  (Recommended), `gen_ai.request.choice.count` (Conditionally Required,
  `!= 1`).
- The pinned span table lists **no** `http.*` attributes for
  `gen_ai.client.inference`; core HTTP attributes are therefore not emitted
  on this span (Section 4.2). The core pin governs `error.type` semantics
  (`_OTHER` fallback, well-known-if-applicable selection rule).
- `error.type` values in Section 5 are ORP's custom values on the standard
  key, per the pinned selection rule (well-known if applicable, else custom,
  else `_OTHER`). **Re-pinning (either component) requires a spec revision**
  — attribute names must not drift silently with library upgrades, and any
  consumer-facing change must be deliberate.
- Span name pattern `{gen_ai.operation.name} {gen_ai.request.model}` per the
  pinned span definition; kind CLIENT (SHOULD; INTERNAL alternative is for
  local in-caller execution and does not apply to this network client).

### 4.4 Never set

Prompt/message content, completion content, tool-call arguments, API keys
(`OPENROUTER_API_KEY`, `GATEWAY_API_KEY`, custom keys), `Authorization` or any
header values, raw error bodies, exception messages/objects, request payload
(except the model/max_tokens/choice-count shape fields above), FinOps tag
values, cost (Phase 1), `http.*` attributes (this span), span status
descriptions, exception events on ORP-created spans (Section 3.4) — noting
ORP cannot control exception recording on embedder-owned parent spans
(Section 2 boundary); leaked current-span state (the previous current span
is always explicitly restored, Section 3.4).

## 5. Privacy, security, and bounded error classification (hard constraints)

1. **Metadata only.** Same contract as `_record_usage()`'s SQLite store: no
   content on spans, ever.
2. **No secrets.** The header envelope (`gateway.py:1574-1576`) and all key
   settings stay out of the tracer.
3. **No automatic exception recording or ending; explicit context
   restoration.** Every span is created with
   `record_exception=False, set_status_on_exception=False,
   end_on_exit=False` (Section 3.4): no exception events on ORP-created
   spans, no auto-derived status or description, and no implicit
   `span.end()` — ORP ends spans explicitly inside a guarded `finally` and
   restores the previous current span via a guarded
   `__exit__(None, None, None)` in the same `finally` (Rev 7), so the ended
   ORP span never remains current for subsequent instrumentation (incl.
   the Ollama fallback).
   Error state is applied manually from the sanitized classification below,
   and a telemetry failure anywhere in acquisition, creation, classification,
   or closure never masks the original exception. Status is set as bare
   `StatusCode.ERROR` — **descriptions are left unset** (Rev 5;
   `error.type` carries the classification). **Parent-span boundary:**
   ORP-created spans never automatically record exception events and ORP
   never explicitly records exception messages/stack traces; an
   embedder-owned parent span remains governed by the embedder's SDK and
   instrumentation configuration, and ORP cannot guarantee external parent
   spans suppress exception recording (Section 2).
4. **Bounded error classification (closed allowlist).** `error.type` may only
   ever be one of:

   | Value | Condition (final logical outcome) | Mapping rule |
   |---|---|---|
   | `rate_limited` | Final response status 429 | — |
   | `upstream_transient` | Final status 502, 503, or 504 | — |
   | `upstream_server_error` | Final status other 5xx | — |
   | `upstream_client_error` | Final status other 4xx | — |
   | `timeout` | `httpx.TimeoutException` raised during the sequence, **including** `ConnectTimeout`, `ReadTimeout`, `WriteTimeout`, `PoolTimeout` | Checked **first**: `ConnectTimeout` is a `TimeoutException` subclass (httpx hierarchy) and maps here, never to `connect_error` |
   | `connect_error` | `httpx.ConnectError` (non-timeout connect failure) | Checked after `TimeoutException` |
   | `transport_error` | Any other `httpx.HTTPError` | Fallback within the transport family |
   | `cancelled` | `asyncio.CancelledError` during the attempt sequence | Caught explicitly (derives from `BaseException`, not `Exception`); re-raised unchanged |
   | `_OTHER` | Any other `Exception` escaping the span scope | Pinned semconv fallback value |

   HTTPX mapping is by ordered `isinstance` checks (`TimeoutException` →
   `ConnectError` → `HTTPError`); the classes are disjoint after the first
   check, so no exception can match two values. No other value, and **never**
   provider/exception-controlled text, may reach `error.type` or any
   attribute.
5. **Loopback-only.** Instrumentation must not open listeners, exporters, or
   network egress by itself (Section 2). Exporter configuration is the
   embedder's decision.
6. **Fail-open for the gateway.** Any tracer/span/helper error is swallowed
   (debug-logged). Tracing must never 500, delay, or alter a request; no-op
   parity is a tested requirement (Section 7, cases 1, 9).
7. **Existing guards untouched.** `secret_guard.redact_messages` still runs
   before `_resolve_payload` (`gateway.py:1493-1498`); spans observe the
   already-redacted payload's shape only. `_safe_json_error` behaviour for the
   client response is unchanged and is **not** reused for span content.

## 6. Configuration

New optional settings in `src/config.py` `Settings` (all default-off):

| Env var | Type | Default | Purpose |
|---|---|---|---|
| `ORP_OTEL_ENABLED` | bool | `false` | Master switch for *emission into the global tracer*. Does **not** configure/export anything by itself (Section 2) |
| `ORP_OTEL_SERVICE_NAME` | str | `orp-gateway` | Informational service-name value for the startup log line; provider/resource config remains external |

- Standard OTel env vars (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`,
  …) are honoured by an embedder-configured SDK, not by ORP code in Phase 1.
- `pyproject.toml`: declare `opentelemetry-api` as an **optional dependency**
  (`[project.optional-dependencies] otel = ["opentelemetry-api"]`) so the
  default install footprint and 3-OS CI matrix are unchanged. The Section 2
  presence check is now complete (API present transitively, SDK absent), so
  this declaration replaces reliance on the transitive dep; it ships with the
  implementation, gated only by approval of this revision.
- **Test SDK is mandatory in CI (Rev 6):** `opentelemetry-sdk` is added to
  the **dev dependency group only** — never to production dependencies — at a
  version compatible with the pinned API, installed in the CI/test
  environment so the span-capture acceptance tests (Section 7) run
  unconditionally. Tests must **not** skip span-capture cases when the SDK is
  absent; a missing SDK in CI is an environment failure, not a skip reason.
  (Production default installs remain SDK-free; test 9's no-SDK subprocess
  case is the sole exception and asserts that posture explicitly.)
- Startup log line (INFO) reports: API import ok/missing, `ORP_OTEL_ENABLED`
  state, and that export requires an external SDK (Section 2).

## 7. Test plan (hermetic, Phase 1 acceptance)

New `tests/test_otel_phase1.py`, following the existing
`app.state.upstream_transport` fake-transport pattern. Spans captured with an
in-memory exporter/processor attached to a test tracer provider (test-only SDK
use; production code stays API-only). The SDK is a **mandatory dev
dependency** installed in CI (Section 6) — span-capture cases never skip when
it is absent. All cases assert **no sentinel content** (see privacy
assertions) in addition to their primary claim.

1. **Disabled parity:** `ORP_OTEL_ENABLED=false` (default) → non-streaming
   request returns byte-identical body/headers to baseline, `_record_usage`
   record unchanged, zero finished spans. Also: API import blocked
   (simulated) → identical parity, no exception. *(Asserts Sections 2, 3.1.)*
2. **Logical success span:** enabled, fake `200` with usage/finish_reason/id →
   exactly one span, kind CLIENT, name `chat {payload_model}`;
   `gen_ai.operation.name=chat`, `gen_ai.provider.name=openrouter`,
   `gen_ai.request.model` = sent model, `gen_ai.request.max_tokens` = the
   dispatched `max_tokens` value, `gen_ai.response.id` = body `id`;
   response attributes from the (only) response: `gen_ai.response.model`,
   `gen_ai.usage.*` copied verbatim as applicable (see test 15),
   `gen_ai.response.finish_reasons` one-element array;
   `orp.requested_model`/`orp.is_paid` correct; **no** `error.type`, **no**
   cost attribute, **no** `http.*` attribute anywhere, **zero span events**;
   span closed before `_record_usage` runs (ordering asserted via
   fake-transport call log). Sub-cases: `gen_ai.request.choice.count` —
   request with `n=3` (raw-model path so `n` survives resolution) ⇒ attribute
   `3`; `n` absent or `n=1` ⇒ attribute absent. Strict-integer sub-cases:
   dispatched `max_tokens` as a string or `True` ⇒ attribute omitted (never
   coerced); `n` as a string/`True` ⇒ `choice.count` omitted.
3. **Transient primary failure + successful retry (Option A proof):** fake
   transport `503` (primary) then `200` (retry via `fallbacks[0]`) → exactly
   one span; span status **UNSET/success**, **no `error.type`** (and no
   `http.response.status_code` — Section 4.2), **zero span events**, response
   attributes (`response.model`/`response.id`/`usage.*`/`finish_reasons`)
   taken from the **retry** response; intermediate `503` does not appear as
   an error on the span; HTTP response to client is the retry `200`; SQLite
   record unchanged (success against fallback actual model); span duration
   covers both attempts (asserted via span start/end bracketing both
   fake-transport calls). *(Asserts Section 3.3 Option A.)*
4. **Final failure classification:** (a) fake `503` then `502` (retry also
   fails) → span ERROR, `error.type=upstream_transient` (from final 502);
   (b) fake `500` and fake `401` without retry (sentinel-bearing bodies,
   including an `id`-shaped field planted in each error body) →
   `upstream_server_error` / `upstream_client_error` respectively, and
   **`gen_ai.response.id` absent** in both (success-only rule, Section 4.2).
   Sentinel (and the planted error-body `id`) absent from **every**
   attribute, event, and status; client responses still via
   `_safe_json_error` unchanged.
5. **Transport exception mapping:** fake transport raises
   `httpx.ConnectError` whose message embeds a sentinel (primary attempt) →
   span `error.type=connect_error`, status ERROR, sentinel absent everywhere;
   gateway behaviour identical to today (re-raise, or Ollama forward for
   `router/fast` with the fake remaining intact; the GenAI span is closed by
   then — see case 13). Sub-case: transport raises `httpx.ConnectTimeout`
   (sentinel message) → `error.type=timeout` (ordered-mapping proof,
   Section 5), **not** `connect_error`. Event absence is proven by test 14.
6. **Missing provider fields omitted, never fabricated:** fake `200` with
   empty/absent `usage`, `model`, `id`, `choices` → span omits
   usage/response-model/response-id/finish attributes entirely (no zeros, no
   empty strings); gateway/SQLite unchanged.
7. **Streaming untouched:** streaming request with OTel enabled → zero
   `gen_ai.*` spans, SSE bytes identical to baseline. *(Scope guard.)*
8. **Adapters share the logical span:** non-streaming `POST /v1/messages` and
   `POST /v1/responses` (fake 200s) each yield exactly one logical span with
   correct `gen_ai.request.model` provenance (they share
   `_execute_chat_completion`); streaming adapter variants yield zero spans.
9. **Enabled without SDK (no-op provider parity):** fresh interpreter state
   with **no SDK installed and no global provider set** (dedicated subprocess,
   or ordered before any test installs a provider; asserts the global tracer
   provider is still the default no-op proxy), `ORP_OTEL_ENABLED=true` → a
   non-streaming request succeeds byte-identically to baseline, **zero spans
   are exported anywhere** (nothing attaches to the no-op provider; gateway
   does not install one), `_record_usage` record unchanged, no exception, and
   the Section 6 startup log line (enabled + SDK required) is emitted.
   *(Asserts Sections 2, 5.6 — the default-install behaviour.)*
10. **Cancellation lifecycle:** fake transport blocks until cancelled
    (`asyncio.Event().wait()`); the request task is cancelled mid-attempt →
    exactly one span, status ERROR, `error.type=cancelled`, sentinel absent,
    **zero span events**; `CancelledError` propagates out of the handler
    unchanged (task ends cancelled — not swallowed, not converted, no Ollama
    forward, no success `_record_usage` record: byte-identical to today's
    behaviour). *(Asserts Section 3.4.)*
11. **Unexpected exception lifecycle:** fake transport raises
    `RuntimeError` with a sentinel message → exactly one span, status ERROR,
    `error.type=_OTHER`, sentinel absent from every attribute/event/status;
    the `RuntimeError` propagates exactly as today (no `httpx.HTTPError`
    handling, no Ollama forward, FastAPI-visible behaviour unchanged).
    *(Asserts Sections 3.4, 5.)*
12. **Multi-choice finish reasons:** fake `200` with three choices
    (`finish_reason` = `stop`, `length`, `tool_calls`) →
    `gen_ai.response.finish_reasons == ["stop", "length", "tool_calls"]`
    (all positions, returned order). Sub-case: middle choice missing
    `finish_reason` ⇒ `["stop", "error", "tool_calls"]` (pinned position
    rule, Section 4.2). Sub-case: `choices` absent ⇒ attribute omitted.
    *(Asserts Section 4.2.)*
13. **Ollama boundary:** `router/fast` with `ollama_base_url` set; upstream
    transport raises `httpx.ConnectError` (sentinel), fake Ollama returns
    `200` → exactly one GenAI span: status ERROR,
    `error.type=connect_error`, `gen_ai.provider.name=openrouter`, span
    **ended before** the Ollama transport call (ordering asserted via call
    log timestamps); client receives the Ollama `200`; SQLite record
    (`provider="ollama-local"`) unchanged. Sub-case (final `>=500` branch):
    upstream sequence ends in a final `503` ⇒ span ERROR
    `error.type=upstream_transient`, likewise ended before the Ollama call,
    client receives Ollama `200`. *(Asserts Section 3.3 Ollama boundary.)*
14. **No automatic exception recording; fail-open creation and closure
    (security proof):** enabled, fake transport raises `httpx.ConnectError`
    with a sentinel in its message (and a sentinel-bearing `__cause__`
    chain) → exactly one span asserting ALL of: (a) `span.events == []` —
    **no exception event exists at all** (not merely "sentinel absent from
    attributes"); (b) span status description empty; (c) `error.type`
    present (`connect_error`); (d) sentinel absent from every attribute
    value. Sub-case (telemetry-failure non-masking on the exception path):
    the span's `set_attribute`/`set_status` are monkeypatched to raise
    `RuntimeError` during exception handling → the **original**
    `httpx.ConnectError` object (identity-checked) still propagates out of
    the handler unchanged; gateway behaviour otherwise identical.
    Sub-case (guarded closure): the span's `end()` is monkeypatched to raise
    `RuntimeError` while the original `ConnectError` is propagating →
    identity-checked original still propagates unchanged (with
    `end_on_exit=False` the only `end()` call is ORP's guarded one — this
    sub-case proves the guard). Sub-case (guarded creation): tracer
    acquisition / span creation is monkeypatched to raise → the request
    proceeds uninstrumented and succeeds byte-identically (no-op fallback,
    never aborted). *(Asserts Sections 3.4, 5.3.)*
15. **Usage breakdowns without double-counting:** fake `200` whose usage is
    `prompt_tokens=1000`, `completion_tokens=300`,
    `prompt_tokens_details={cached_tokens: 400, cache_write_tokens: 50}`,
    `completion_tokens_details={reasoning_tokens: 120}` → one span with
    `gen_ai.usage.input_tokens == 1000` (exactly the total — **not**
    1000+400+50), `gen_ai.usage.output_tokens == 300` (exactly the total —
    **not** 300+120), `gen_ai.usage.cache_read.input_tokens == 400`,
    `gen_ai.usage.cache_write.input_tokens == 50`,
    `gen_ai.usage.reasoning.output_tokens == 120`. Sub-cases: breakdown
    fields with value `0` ⇒ breakdown attribute omitted (pinned non-zero
    rule); breakdown fields absent ⇒ totals present, breakdowns absent;
    non-int breakdown values (string/bool) ⇒ that breakdown omitted.
    *(Asserts Sections 4.2, 4.3.)*
16. **Custom-provider exclusion (Rev 6 guard):** a `custom:*` model request
    (fake custom transport returning `200`; custom target configured for the
    test) with OTel enabled → **zero** spans captured, and in particular no
    span carrying `gen_ai.provider.name=openrouter` or any `gen_ai.*`
    attribute; response, SQLite record, and downstream behaviour identical
    to the uninstrumented custom path. *(Asserts Sections 3.2, 4.1, 8.)*
17. **Context restoration (Rev 7 — current-span hygiene):** the test opens
    an ambient parent span (via the test provider's tracer), then drives a
    non-streaming request with OTel enabled, asserting ALL of: (a) the
    captured ORP span's parent context is the ambient parent (same trace,
    parent span id == ambient span id); (b) **inside** the fake upstream
    transport, `trace.get_current_span()` is the ORP span (proves the ORP
    span was current during the operation); (c) after the request completes,
    `trace.get_current_span()` is the ambient parent again — the ended ORP
    span does not remain current. Sub-cases repeat (b)+(c) for: successful
    retry after a transient primary failure; final HTTP failure (`503`); a
    transport `ConnectError`; cancellation mid-attempt; and an unexpected
    `RuntimeError` — in every case (c) holds and the original exception (if
    any) propagates identity-unchanged (pairs with test 14). Ollama
    sub-case: `router/fast` with `ollama_base_url` set and the upstream
    transport raising `ConnectError` → inside the fake Ollama transport,
    `trace.get_current_span()` is the **ambient parent** (restoration
    happened before the fallback executed), not the ended ORP span; the
    client still receives the Ollama `200` and the SQLite record is
    unchanged (pairs with test 13). *(Asserts Section 3.4 context
    restoration.)*

Cross-cutting privacy assertion (all enabled cases): sentinel prompt and
sentinel API-key-shaped strings planted in request messages and fake error
bodies; assert neither appears in any span attribute value, event, or status
description. Absence assertions (all enabled cases): no attribute key
containing `cost` exists on any span; no attribute key starting with `http.`
exists on the GenAI span; **span event lists are empty** in every case;
**status descriptions are empty** on every error span. Strict-integer
assertion (usage-bearing cases): string/bool-typed provider usage values
produce omitted attributes, never coerced integers.

Verification gates: `pytest` (existing 104-test baseline green + new file),
`ruff` clean. No live network in CI. Tests run with the fake transport only;
the in-memory test provider never touches the network. The test SDK is a
mandatory dev dependency (Section 6): span-capture cases run in CI without
skipping; only test 9's dedicated no-SDK subprocess exercises the SDK-absent
posture.

## 8. Explicitly out of scope (Phase 1)

- SDK installation/initialization, tracer-provider or exporter bootstrap,
  resource attributes (except the informational startup log line).
- Streaming spans (`gateway.py:1663` path) and SSE events.
- Per-attempt/child spans for the primary post or the retry, attempt events
  (attempt counts, transient-failure markers), and OpenRouter `models[]`
  failover attribution. (Option B HTTP-attempt spans — the natural home of
  `http.*` attributes — are a possible future slice, explicitly not Phase 1;
  see Sections 3.3, 4.2.)
- Ollama spans (`_forward_to_ollama`) and custom-provider spans
  (`custom:*` rewrite path, `gateway.py:1566-1579`) — no span of any kind is
  created for custom-provider requests (Section 3.2 guard, test 16), and no
  `gen_ai.provider.name` value is defined for those paths in Phase 1. The
  Phase 1 span ends at the upstream failure when Ollama subsequently serves
  (Section 3.3); cancellation during an Ollama forward is likewise out of
  scope.
- `http.request.method` / `http.response.status_code` on the GenAI span
  (multi-attempt ambiguity, Section 4.2).
- SERVER spans/middleware instrumentation, metrics/logs signals, baggage,
  trace-context propagation.
- `record_exception` (any form) and any status-description text derived from
  provider/exception content; automatic exception recording is disabled at
  span creation (Sections 3.4, 5.3) rather than merely avoided by convention.
- Cost attributes on spans (any `orp.*` cost key) and FinOps tag attributes
  (`session_id`/`task_id`/`repo`/`mode`).
- Phase 13 items (atomic SQLite reservations, streamed body limits,
  multi-endpoint rate limits, single-source version, `noindex`).

## 9. Corrections to the originating brief (retained from Rev 1)

1. **Retry location:** primary post `gateway.py:1586`, retry post `1590`, both
   inside one `_upstream_client()` block (`1585`).
2. **Timeout:** shared client `timeout=120.0` (`gateway.py:313`, `_lifespan`
   `85`), not a per-request OTel deadline.
3. **Fallback semantics:** `fallbacks[0]` retry fires only on transient
   statuses with a non-empty fallback list; OpenRouter `models[]` failover
   (`gateway.py:260`) is upstream-invisible except via `response.model`.
4. **No pre-existing OTel spec in repo:** prior "telemetry" = SQLite FinOps,
   OpenRouter 30m stats, UI panels. This document is the span contract.

## 10. Revision 2 corrections to Rev 1 (review-driven, retained)

1. **API-only limitation explicit** (Section 2): no SDK install/init/export by
   ORP; no-SDK ⇒ no-op spans; external SDK ⇒ global provider; no-op parity
   tested; startup log line.
2. **Raw error text removed from spans entirely** (Sections 3.4, 5): no
   truncated-body messages, no `record_exception` messages/objects;
   closed-allowlist `error.type` + fixed description.
3. **Provenance explicit per attribute** (Section 4): provider fields verbatim
   or omitted; no fabricated zeros; no tag attributes.
4. **Test cases sharpened** (Section 7): sentinel-leakage assertions cover
   status text and exception messages; missing-field omission case; lifecycle
   ordering vs `_record_usage`.

## 11. Revision 3 corrections to Rev 2 (review-driven, retained)

1. **Convention pins corrected** (Section 4.3): GenAI
   `semantic-conventions-genai@v0.1.0` (first standalone release, Development
   status) + core `semantic-conventions@v1.45.0` (its dependency). Rev 2's
   lone "`v1.45.0`" pin conflated core with GenAI. Reference is the tagged
   `v0.1.0` `client-inference.md`. Re-pinning either component requires a
   spec revision.
2. **Span meaning resolved to Option A** (Section 3.3): `gen_ai.client.inference`
   is a **logical operation** span per the pinned convention (covers retries
   until response received or terminal failure/cancellation). One span wraps
   primary + existing retry; successful retry ⇒ successful span. Rev 2's
   primary-attempt span (error-on-503-then-retry-success) is withdrawn as
   semantically mislabelled. Option B (HTTP attempt spans) recorded as
   rejected-for-Phase-1 alternative.
3. **Standard vs ORP-specific attributes separated** (Sections 4.1, 4.1b, 4.2):
   standard keys only under pinned names; `gen_ai.response.id` (standard,
   Recommended) replaces Rev 2's `orp.generation_id`;
   `orp.requested_model` / `orp.is_paid` remain ORP keys. (The Rev 3 drop of
   `gen_ai.request.max_tokens` is reversed in Rev 4 — see Section 12.1.)
4. **Cost removed from spans** (Sections 4.2, 8): cost is not a standard
   GenAI attribute at this pin; authoritative cost stays in the SQLite
   FinOps ledger. Any future span cost must be a documented `orp.*` key
   distinguishing provider-reported from computed cost. Rev 2's
   `orp.cost_usd` is withdrawn; test 2 + cross-cutting assertion now prove
   cost absence.
5. **Retry test rewritten** (Section 7, case 3): asserts the Option A
   contract — single span, success outcome, final-response attributes,
   duration bracketing both attempts — replacing Rev 2's error-span
   assertion. Case 4 extended with final-failure (503→502) classification.

## 12. Revision 4 corrections to Rev 3 (review-driven, retained)

1. **`gen_ai.request.max_tokens` restored** (Section 4.1): Recommended in the
   tagged `v0.1.0` table; Rev 3's drop rested on an incomplete reading of the
   pre-move draft. Source is the dispatched `payload["max_tokens"]`.
2. **`gen_ai.request.choice.count` added** (Section 4.1): Conditionally
   Required (`!= 1`) in the pinned table; source `payload["n"]` as resolved,
   set iff present and `!= 1`.
3. **Finish reasons cover all choices** (Section 4.2): one entry per returned
   choice in order (was `choices[0]` only); missing/non-string reason on a
   returned choice ⇒ pinned `"error"` marker for that position; `choices`
   absent/empty ⇒ attribute omitted. Test 12 proves all three.
4. **Ollama boundary fixed explicitly** (Sections 1, 3.3): the span ends at
   the upstream failure, before any Ollama serving, in both trigger paths
   (exception handler and final-`>=500` branch); the span therefore records
   the upstream failure even when the client receives a successful Ollama
   response, and never attributes an Ollama result to the OpenRouter
   operation. Test 13 proves ordering and outcome.
5. **`http.*` attributes removed from the logical span** (Sections 4.2, 4.3,
   4.4, 8): the pinned span table lists none, and a single status code over
   1–2 attempts is ambiguous. Tests 2–4 now assert their absence; they belong
   to a future per-attempt HTTP span (Option B), not Phase 1.
6. **HTTPX exception mapping unambiguous** (Sections 3.4, 5): ordered
   `isinstance` checks — `TimeoutException` (incl. `ConnectTimeout`) ⇒
   `timeout` first, then `ConnectError` ⇒ `connect_error`, then other
   `HTTPError` ⇒ `transport_error`. `ConnectTimeout` no longer appears under
   two values. Test 5 sub-case proves `ConnectTimeout ⇒ timeout`.
7. **Cancellation lifecycle explicit** (Sections 3.4, 5): `CancelledError`
   ⇒ status ERROR, `error.type=cancelled` (documented custom value),
   re-raised unchanged, no Ollama forward / no usage record — identical to
   today. Test 10 proves propagation and classification.
8. **Unexpected-exception lifecycle explicit** (Sections 3.4, 5): any other
   escaping `Exception` ⇒ ERROR + `_OTHER`, re-raised unchanged; test 11
   proves `RuntimeError` parity.
9. **Enabled-without-SDK acceptance test added** (Sections 2, 6, 7 case 9):
   the previously gated SDK-presence check is now run and recorded
   (API present, SDK/exporter absent ⇒ no-op is the default-install
   behaviour); case 9 proves byte-identical responses, zero export, and the
   startup log line in a fresh no-SDK interpreter state. The optional-
   dependency declaration is accordingly ungated (approval-gated only).

## 13. Revision 5 corrections to Rev 4 (review-driven)

1. **Automatic exception recording disabled (security blocker)** (Sections
   2, 3.4, 5.3, 7 case 14): verified live that the installed API defaults
   `record_exception=True, set_status_on_exception=True`; every span is now
   specified with both `False`, error state applied manually, status
   descriptions unset, and telemetry failure during exception handling
   proven (by identity-checked test) never to mask the original exception.
   Test 14 asserts `span.events == []` — event absence, not merely sentinel
   absence.
2. **Token breakdowns mapped** (Sections 4.2, 4.3): `cache_read` /
   `cache_write` / `reasoning` GenAI attributes from OpenRouter's
   `prompt_tokens_details` / `completion_tokens_details`, pinned
   "when available and non-zero"; totals remain the provider's
   `prompt_tokens` / `completion_tokens` verbatim — breakdowns are subsets,
   never added. Test 15 proves no double-counting.
3. **`gen_ai.response.id` success-only** (Section 4.2): recorded only on a
   2xx final response, never from an upstream error body; test 4's planted
   error-body `id` proves absence.
4. **Strict integer validation** (Section 4.2): `max_tokens`, `n`, and all
   usage values must be true `int` (`type(v) is int`, bool excluded,
   `>= 0`); strings/floats/bools ⇒ attribute omitted, never coerced.
5. **Status descriptions unset** (Sections 3.4, 5.3): bare
   `StatusCode.ERROR`; `error.type` is the sole classification carrier.

## 14. Revision 6 corrections to Rev 5 (review-driven)

1. **Fail-open span closure + creation** (Sections 2, 3.4, 5.3, 7 case 14):
   verified live that `end_on_exit=True` is the API default
   (`trace/__init__.py:361`), so Rev 5's context-manager closure was not
   actually guarded. Every span is now created with `end_on_exit=False` and
   ended explicitly inside a guarded `finally`; tracer acquisition and span
   creation are guarded with a no-op fallback. Test 14 extended with
   failing-`end()` and failing-creation sub-cases (identity-checked).
2. **Parent-span privacy boundary clarified** (Sections 2, 4.4, 5.3): the
   no-exception-recording guarantee covers ORP-created spans only; ORP
   never records exception messages/stack traces, and embedder-owned parent
   spans remain governed by the embedder's SDK — ORP cannot guarantee their
   suppression.
3. **Custom-provider exclusion made contractual** (Sections 3.2, 3.3, 4.1,
   8): only the OpenRouter path may create the `gen_ai.client.inference`
   span; new test 16 proves a `custom:*` request creates no
   OpenRouter-labelled span.
4. **Test SDK mandatory in CI** (Sections 6, 7): `opentelemetry-sdk` joins
   the dev dependency group (never production); span-capture tests must not
   skip when it is absent (test 9's no-SDK subprocess aside).

## 15. Revision 7 correction to Rev 6 (review-driven)

1. **Missing context-manager exit (the final blocker)** (Section 3.4, test
   17): `end_on_exit=False` disables automatic ending but not the context
   restoration performed by `use_span.__exit__` (inner-`finally` detach,
   verified in the installed 1.46.1 source). The Rev 6 sketch called
   `__enter__()` without `__exit__()`, leaving the ended ORP span current
   and contaminating subsequent instrumentation — notably the Ollama
   fallback's parentage. The helper now explicitly calls
   `span_cm.__exit__(None, None, None)` in the same guarded `finally` as
   `span.end()`: restoration without ending, recording, or status-setting
   (the live exception is never passed in, so the `use_span` exception
   handler — including its parent-propagation path — is never triggered by
   ORP cleanup). New test 17 proves parentage, currency during the
   operation, and restoration after success/retry/HTTP failure/transport
   error/cancellation/unexpected exception, plus restoration-before-Ollama.

## 16. Approval gate

Implementation (Section 7 tests + `src/otel.py` + the single logical-span wrap
around the non-streaming attempt sequence at `gateway.py:1585-1590` +
optional API dependency + mandatory dev test SDK + startup log line) begins
**only** after principal approval of this revision. Until then: no code, no
dependency changes, no merges.

### Implementation record (2026-12-16, Rev 7 approval)

Implemented and verified on `feat/gateway-otel-phase1` (branched from `main` @ `8c2136c`; implementation commit `28f0591`, docs follow-up `b78cf41`, PR #18):

- `src/otel.py` (new) — API-only instrumentation: guarded creation,
  `record_exception=False` / `set_status_on_exception=False` /
  `end_on_exit=False`, explicitly guarded `__exit__(None, None, None)` context
  restoration then guarded `span.end()`, manual sanitized `error.type`/ERROR,
  strict-integer attribute rules, success-only `response.id`, token-breakdown
  mappings without double-counting.
- `src/gateway.py` — one logical CLIENT span around the non-streaming
  OpenRouter primary/retry sequence (OpenRouter-path guard; streaming,
  custom-provider and Ollama paths create no span); startup log line.
- `src/config.py` — `ORP_OTEL_ENABLED` (default `false`),
  `ORP_OTEL_SERVICE_NAME` (default `orp-gateway`).
- `pyproject.toml` / `uv.lock` — optional extra `otel = ["opentelemetry-api>=1.46"]`
  and mandatory dev dependency `opentelemetry-sdk>=1.46`; production
  `dependencies` unchanged (lockfile diff adds only `opentelemetry-sdk` and
  `opentelemetry-semantic-conventions`).
- `tests/test_otel_phase1.py` — 45 tests covering §7 cases 1–17 (incl.
  parametrized sub-cases). Test-harness note: FastAPI's native telemetry
  auto-activates once an SDK provider exists, so the session fixture disables
  `NativeTelemetry.enabled()` (test-only patch) to keep cases 14/17 focused on
  the ORP span; production code is unaffected.

Verification (2026-12-16): Phase 1 suite 45/45 passed; full suite 149/149
(104 baseline + 45 new); `ruff check` clean on all changed files.

Integrity gate (2026-12-17): branch `feat/gateway-otel-phase1` (base `main` @ `8c2136c`, implementation `28f0591`, docs `b78cf41`, PR #18 open, CI 5/5 green on `50118345846`); protected `docs/model-updates.md` untouched. Merge and release require separate approval.
