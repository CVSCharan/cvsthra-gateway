# ADR — Gateway Unknown-Cost & Ambiguous Execution Reconciliation

- **Status:** `PROPOSED` (Conservative hold implemented in PR #42 without schema change; Schema v3 `unknown_cost` status deferred for approval)
- **Context:** `cvsthra-gateway` Schema v2 (`budget_reservations(id, month, reserved_usd, created_at)`) previously released reservations unconditionally in `finally:`, allowing interrupted streams, timeouts, and missing-usage `200` responses to settle as `$0.00` and bypass `monthly_cap_usd`.

## Decision

1. **Immediate backward-compatible safeguard (PR #42, Schema v2):**
   - Confirmed pre-dispatch `httpx.ConnectError` and confirmed `>= 400` rejections release the `budget_reservations` row.
   - Completed requests with `usage` (or non-paid `is_paid=False` routes) settle actual `cost_usd` and release the reservation.
   - Ambiguous outcomes (`httpx.ReadTimeout` / post-connect `HTTPError`, partial/aborted streams with `recorded=False`, or `is_paid=True` `200` responses missing `usage`) **retain** the `budget_reservations` row so repeated interrupted requests cannot exceed `monthly_cap_usd`.
   - `prune_stale_budget_reservations(older_than_seconds=3600)` bounds hold lifetime across restarts so holds do not leak permanently.

2. **Future Schema v3 alignment with `cvsthra-cloud` (requires separate approval):**
   - Add `status TEXT NOT NULL DEFAULT 'active'` (`active | unknown_cost | released | reconciled | expired`) to `budget_reservations` and `cost_status` to `requests`.
   - Expose explicit reconciliation (`POST /api/finops/reconcile`) so `unknown_cost` holds persist cleanly until reconciled against upstream generation IDs.
