# Phase 1A Implementation Specification (Amended) — `orp-gateway` (`v0.8.0`)

- **Branch:** `feat/phase-1a-meta-router-and-contracts`
- **Verified Baseline:** `main` @ `e6e5fc7` (`v0.7.2` runtime + Gate 0 docs; `164 passed` pytest, `ruff check` & `ruff format --check` clean across 61 files)
- **Status:** `FROZEN (Phase 1A)` — Ready for PR 1 (Contracts & Security) → PR 2 (Provider Pool & Meta-Router).

---

## 1. Baseline Audit & Execution Hook Points (Verified)

| Area | Verified Current State | Phase 1A Target |
| :--- | :--- | :--- |
| **Routes & OpenAPI** | `47` `@app.(get\|post\|put\|patch\|delete)` handlers in `src/gateway.py`; only `3` declare `response_model` (`src/gateway.py`, `src/otel.py`). | Add Pydantic v2 `response_model`s in `src/schemas.py` for all JSON `/api/*`, `/health`, and `/v1/models` routes so `/openapi.json` exports typed schemas for `@cvsthra/contracts`. |
| **CORS & Auth Boundary** | No `CORSMiddleware` in `src/gateway.py`. `gateway_api_key` defaults to `"local-dev-key-change-me"` (`src/config.py:48`), returned on `/api/local-session` (`src/gateway.py:522`). | Loopback-only binding (`127.0.0.1`) remains primary; add explicit `CORSMiddleware` (`127.0.0.1:*`, `localhost:*`, `tauri://localhost`) + `sec-fetch-site` protection on `/api/local-session` + per-install `cvsthra_gw_*` token (`0600`), honoring explicit `GATEWAY_API_KEY` overrides. |
| **Inference Entry Point** | `_execute_chat_completion(request, body)` (`src/gateway.py:1506`) serves `/v1/chat/completions` (`:1902`), `/v1/messages` (`:1911`), and `/v1/responses` (`:1940`), calling `custom_providers.resolve_custom_target` (`:1644`) and `db.reserve_budget` (`:1661`). | Plug `meta_router.select_route(...)` into `_execute_chat_completion` right before `db.reserve_budget`, preserving existing Master Brain, role profiles, explicit model IDs, and `custom:` behavior unless `free_first` / `router/auto` / pool routing is active. |
| **Providers & DB** | `src/custom_providers.py` stores 1 entry per `provider_id` in `providers.json` + `.env` (`ORP_PROVIDER_<ID>_KEY`); `src/db.py` (`init_db` at `:142`) has 10 SQLite tables without `PRAGMA user_version` migrations. | Add versioned SQLite migrations (`PRAGMA user_version`, `FOREIGN KEY` constraints with `ON DELETE CASCADE`, rollback notes) for `provider_accounts`, `provider_account_health`, `provider_account_usage`, and `provider_account_capabilities`. |

---

## 2. Mandatory Design Specifications

### 2.1 Contracts (`src/schemas.py`) — PR 1
Define Pydantic v2 response models for all JSON routes (`/health`, `/api/local-session`, `/api/spend`, `/api/events`, `/api/profiles*`, `/api/bandit`, `/api/free-models`, `/api/doctor`, `/api/budget`, `/api/settings`, `/api/providers*`, `/api/provider-accounts*`, `/api/meta-router/select`, `/api/mcp-servers*`, `/api/analytics/*`, `/api/ledger`, `/api/chats*`, `/api/master-brain*`, `/api/actions/*`, `/v1/models`) preserving existing response keys.

### 2.2 CORS & Per-Install Token Security (`src/gateway.py`, `src/config.py`) — PR 1
- **CORS is not an auth boundary:** Keep Gateway bound to `127.0.0.1` (`gateway_host`), validate exact origins (`http://127.0.0.1(:port)?`, `http://localhost(:port)?`, `tauri://localhost`), and enforce `sec-fetch-site` (`same-origin` / `same-site` / `none`) on `/api/local-session`.
- **Token provisioning:** If `GATEWAY_API_KEY` is unset or still `"local-dev-key-change-me"`, generate and store `cvsthra_gw_<32-byte-urlsafe>` in `data_dir / ".gateway_token"` (`0600`). Never log the token. Preserve explicit `GATEWAY_API_KEY` env/test overrides for full backward compatibility.

### 2.3 Database Migrations, Credential Resolver & Provider Pool (`src/db.py`, `src/provider_pool.py`) — PR 2
1. **Versioned SQLite Migrations (`PRAGMA user_version`):**
   - Enable `PRAGMA foreign_keys = ON` on every connection.
   - Track schema version via `PRAGMA user_version` (`v1` baseline → `v2` provider pool tables) with idempotent `init_db` and documented down/rollback SQL for `v2` tables.
2. **Normalized Tables:**
   - `provider_accounts`: `id` (PK), `provider`, `auth_type` (`api_key | oauth | cli_session`), `billing_class` (`free_inference | promotional_credit | free_trial | byok | local_inference`), `label`, `priority`, `status` (`active | disabled | revoked`), `requires_payment_method`, `expires_at`, `credential_ref`, `created_at`, `updated_at`.
   - `provider_account_health`: `account_id` (PK, FK → `provider_accounts.id` `ON DELETE CASCADE`), `health_status` (`healthy | degraded | cooldown | auth_error | restricted`), `last_success_at`, `last_failure_at`, `cooldown_until`, `last_error_code`, `last_failure_scope`.
   - `provider_account_usage`: `id` (PK), `account_id` (FK → `provider_accounts.id` `ON DELETE CASCADE`), `window_type` (`5h | daily | weekly | monthly`), `used`, `limit_value`, `remaining_value` (`NULL` when unknown), `rpm_limit`, `rpd_limit`, `resets_at`, `reset_timezone`, `confidence` (`verified | estimated | manual`), `observed_at`, with `UNIQUE(account_id, window_type)`.
   - `provider_account_capabilities`: `account_id` (PK, FK → `provider_accounts.id` `ON DELETE CASCADE`), `supports_streaming`, `supports_tools`, `supports_structured_output`, `supports_vision`, `supports_usage_api`, `supports_quota_windows`, `supports_cancellation` — tri-state (`True` supported, `False` unsupported, `NULL` **unknown**).
3. **Credential-Reference Resolver (`resolve_credential(credential_ref)`):**
   - SQLite stores **only** `credential_ref` (e.g. `env:OPENROUTER_API_KEY`, `env:ORP_PROVIDER_BANSOS_KEY`, `keychain:<account_id>`, `none:ollama`).
   - API responses and logs return only `credential_present: bool` and masked hint (`••••`); raw secrets never enter SQLite, logs, or `/api/provider-accounts*`.
   - Idempotent startup/sync import from `OPENROUTER_API_KEY`, `OLLAMA_BASE_URL`, and `providers.json` (`UPSERT` by deterministic `account_id`).

### 2.4 Meta-Router, Explainability & Failure Classification (`src/meta_router.py`, `src/gateway.py`) — PR 2
1. **Execution Integration:**
   - Inside `_execute_chat_completion` (`src/gateway.py:1506`), when routing via `free_first` / `router/auto` (or an eligible pool target), `meta_router.select_route(...)` selects the candidate account + model + endpoint/headers **before** `db.reserve_budget(...)`.
   - Existing explicit model IDs, Master Brain, role profiles, and `custom:` prefixes continue working unchanged.
2. **Tri-State Capability & Honest Quota Gate:**
   - Reject accounts where required capabilities (`tools`, `structured_output`, `vision`, `streaming`) are explicitly `False` (`unsupported`); flag `NULL` (`unknown`) capabilities transparently without pretending they are verified.
   - Preserve `confidence` (`verified | estimated | manual`); when `remaining_value` is `NULL`, represent quota as **unknown** (never synthesize remaining capacity).
3. **Explainable Routing Decision (`RouteDecision`):**
   Every selection (both live in `_execute_chat_completion` and dry-run `POST /api/meta-router/select`) produces a structured trace:
   - `candidates_considered` (with `billing_class`, `quota_confidence`, `health_status`)
   - `rejections` (account ID + reason, e.g., `cooldown_active`, `capability_unsupported`, `paid_fallback_disallowed`)
   - `selected_account_id`, `selected_model`, `selected_provider`
   - `paid_fallback_permitted` (`bool`) and `budget_reservation_id`
4. **Scoped Failure Classification & Idempotent Failover:**
   - `429` → `rate_limit_cooldown` (set `cooldown_until` from `Retry-After` or backoff).
   - `402` → distinguish `provider_credit_exhausted` (account-level) from `workspace_budget_exhausted` (Gateway `reserve_budget` / monthly cap—halts immediately).
   - `401` → `credential_invalid` (disable account until re-auth).
   - `403` → scoped classification (never blindly disable whole account): `credential_invalid` | `account_restricted` | `model_forbidden` | `capability_unavailable` | `workspace_policy_denied`.
   - **Idempotent Failover Guard:** Before retrying on another account, check execution state (`upstream_dispatched`, `bytes_received`, `idempotency_key`). **Never** retry an uncertain request that may already have been billed or executed upstream.

---

## 3. Two-PR Implementation Sequence & Acceptance Criteria

1. **PR 1 — Contracts & Security:** `src/schemas.py` + `response_model`s across all 47 routes, OpenAPI coverage test, `CORSMiddleware`, `/api/local-session` origin check, per-install `.gateway_token` provisioning, and `GATEWAY_API_KEY` backward-compatibility tests.
2. **PR 2 — Provider Pool, Meta-Router & Execution Integration:** `PRAGMA user_version` SQLite migrations, `provider_pool.py` + credential resolver + idempotent import, `meta_router.py` (`free_first`, explainable `RouteDecision`, scoped `401`/`402`/`403`/`429` + idempotent failover guard), wired into `_execute_chat_completion`, plus unit/integration/regression tests.

**Release Acceptance Criteria (`v0.8.0`):**
- All intended JSON API routes have typed OpenAPI response schemas.
- Existing clients work with explicit `GATEWAY_API_KEY` overrides.
- Per-install tokens are `0600`-provisioned and never logged.
- Existing provider configs import idempotently without losing credentials or behavior.
- Zero raw credentials appear in SQLite.
- Free/local inference is preferred over promotional and paid inference; paid fallback is impossible without explicit authorization + budget reservation.
- Quota uncertainty (`verified`/`estimated`/`manual` + `NULL` remaining) is represented honestly.
- Failover cannot cause duplicate execution or double-billing.
- All 164 baseline tests + new Phase 1A tests pass, with `ruff check` & `ruff format --check` clean.
