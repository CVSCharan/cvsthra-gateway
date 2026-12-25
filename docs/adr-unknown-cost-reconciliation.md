# ADR — Gateway Unknown-Cost Reconciliation & Endpoint Trust Boundary

- **Status:** `ACCEPTED (Local Schema v3 implemented in PR #42; production migration held pending release authorization)`
- **Scope:** `cvsthra-gateway` financial reservation lifecycle (`src/db.py`, `src/gateway.py`) and endpoint trust boundary (`src/custom_providers.py`).

---

## 1. Unknown-Cost & Ambiguous Execution Reconciliation (Schema v3)

### Problem
In Schema v2, `budget_reservations(id, month, reserved_usd, created_at)` lacked a `status` column, and `prune_stale_budget_reservations(older_than_seconds=3600)` deleted all rows older than 1 hour. Time passing is not evidence that an upstream provider did not charge for an interrupted or ambiguous request.

### Decision (SQLite Schema v3)
1. Add `status TEXT NOT NULL DEFAULT 'active'` (`active | unknown_cost | reconciled | released`), `reconciled_cost_usd REAL`, `reconciled_at TEXT`, `reconciliation_note TEXT` to `budget_reservations`, and `cost_status TEXT NOT NULL DEFAULT 'known'` to `requests`.
2. `reserve_budget` sums `reserved_usd` across `status IN ('active', 'unknown_cost')` so un-reconciled holds count against `hard_cap_usd` across restarts and pruning cycles.
3. Confirmed pre-dispatch `httpx.ConnectError` and confirmed `>= 400` rejections release the reservation.
4. Ambiguous dispatched outcomes (`httpx.ReadTimeout` / post-connect `HTTPError`, partial/disconnected streams with `recorded=False`, or billable `200` responses missing `usage`) transition the reservation to `status = 'unknown_cost'` via `mark_reservation_unknown_cost(...)` and record `cost_status = 'unknown_cost'`.
5. `prune_stale_budget_reservations` deletes **only** `status = 'active'` rows older than 3600s; `unknown_cost` liability never auto-expires.
6. `reconcile_budget_reservation(...)` provides idempotent `BEGIN IMMEDIATE` settlement with audit notes (`reconciliation_note`).

---

## 2. Strict Budget & Unknown Pricing Policy

- `_DEFAULT_ESTIMATE_USD_PER_M` (`$5.00/1M`) and `_DEFAULT_ESTIMATE_OUTPUT_TOKENS` (`4096`) are **fallback estimates only, not guaranteed upper bounds**.
- When `strict_budget=True` (`body.strict_budget` or `X-CVSTHRA-Strict-Budget: 1`) on a billable (`is_paid=True`) route, models without verified pricing in `master_brain` are rejected (`400`) rather than relying on a fallback estimate.

---

## 3. Endpoint Trust Boundary

- `cvsthra-gateway` binds to `127.0.0.1` (`gateway_host`) by default and uses a single `GATEWAY_API_KEY` for both `/v1/chat/completions` and `/api/custom-providers*`. This is a **trusted single-user local administrative boundary**, not separate admin vs. inference RBAC. Shared or remote multi-user deployments must separate admin and inference credentials.
- `upsert_provider` and `validate_endpoint_destination` block URL userinfo, cloud metadata hostnames (`metadata.google.internal`, `metadata.goog`), and link-local/metadata IPs (`169.254.0.0/16`, `fe80::/10`, `fd00:ec2::254`, IPv4-mapped variants) while preserving `localhost` / private-LAN inference.
- `follow_redirects=False` prevents redirect-based credential forwarding; `trust_env=True` preserves local proxy env compatibility. Post-validation TOCTOU DNS rebinding remains a documented residual risk deferred to transport-layer socket pinning if untrusted remote configs are ever supported.
