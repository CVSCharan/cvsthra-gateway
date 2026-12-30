"""Phase 1B.3 S3: Optional local-first durable SQLite sync outbox & transport."""

from __future__ import annotations

import json
import random
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx

from src.cloud_link import (
    DeviceReauthorizationRequiredError,
    _metadata_path,
    _vault_account,
)
from src.contracts_loader import build_validator
from src.credential_vault import CredentialVault, select_credential_vault

AllowedResourceType = Literal["routing_profile", "project", "usage_snapshot"]
OutboxOperation = Literal["PUT", "DELETE"]
OutboxStatus = Literal[
    "pending",
    "inflight",
    "delivered",
    "conflict",
    "reauth_required",
    "terminal_failed",
]

# Cloud S2 retains idempotency keys for 24h; Gateway enforces a 23h replay safety horizon
# before switching ambiguous retries to GET state reconciliation.
DEFAULT_REPLAY_SAFETY_HORIZON_S = 23 * 3600.0
DEFAULT_MAX_RETRY_AGE_S = 7 * 86400.0

_ROUTING_PROFILE_KEYS = frozenset(
    {
        "id",
        "policy_mode",
        "paid_fallback_permitted",
        "strict_budget",
        "allowed_providers",
        "primary_model",
        "fallback_models",
    }
)
_PROJECT_KEYS = frozenset({"id", "name", "default_model"})
_USAGE_SNAPSHOT_KEYS = frozenset(
    {
        "surface",
        "month",
        "spent_usd",
        "reserved_active_usd",
        "unknown_cost_held_usd",
        "unknown_cost_count",
        "hard_cap_usd",
    }
)
_FORBIDDEN_KEY_MARKERS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "prompt",
    "private_key",
)


class SyncPrivacyViolationError(ValueError):
    """Raised fail-closed before persistence when forbidden or non-allowlisted fields appear."""


class OutboxCapacityError(RuntimeError):
    """Raised when the bounded outbox reaches max_pending_items."""


@dataclass(frozen=True)
class OutboxItem:
    id: int
    resource_type: AllowedResourceType
    resource_id: str
    operation: OutboxOperation
    idempotency_key: str
    envelope_json: str
    status: OutboxStatus
    attempt_count: int
    next_attempt_at: float
    last_error: str | None
    cloud_device_id: str | None
    installation_id: str | None
    worker_owner: str | None
    lease_token: str | None
    lease_expires_at: float | None
    reconcile_required: bool
    created_at: float
    updated_at: float


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def serialize_allowlisted_payload(
    resource_type: AllowedResourceType,
    raw_domain_input: dict[str, Any],
) -> dict[str, Any]:
    """Strict allowlist serializer; rejects unknown keys or secret-like markers fail-closed."""
    if not isinstance(raw_domain_input, dict):
        raise SyncPrivacyViolationError("Sync domain payload must be a dict.")

    for key in raw_domain_input:
        lowered = str(key).lower()
        if any(marker in lowered for marker in _FORBIDDEN_KEY_MARKERS):
            raise SyncPrivacyViolationError(f"Forbidden secret-like field in sync payload: {key}")

    if resource_type == "routing_profile":
        extra = set(raw_domain_input.keys()) - _ROUTING_PROFILE_KEYS
        if extra:
            raise SyncPrivacyViolationError(
                f"Non-allowlisted routing_profile fields: {sorted(extra)}"
            )
        required = {"id", "policy_mode", "paid_fallback_permitted", "strict_budget"}
        if not required.issubset(raw_domain_input.keys()):
            raise SyncPrivacyViolationError("Missing required routing_profile fields.")
        payload: dict[str, Any] = {
            "id": str(raw_domain_input["id"]),
            "policy_mode": str(raw_domain_input["policy_mode"]),
            "paid_fallback_permitted": bool(raw_domain_input["paid_fallback_permitted"]),
            "strict_budget": bool(raw_domain_input["strict_budget"]),
        }
        for opt in ("allowed_providers", "primary_model", "fallback_models"):
            if opt in raw_domain_input and raw_domain_input[opt] is not None:
                payload[opt] = raw_domain_input[opt]
        return payload

    if resource_type == "project":
        extra = set(raw_domain_input.keys()) - _PROJECT_KEYS
        if extra:
            raise SyncPrivacyViolationError(f"Non-allowlisted project fields: {sorted(extra)}")
        if "id" not in raw_domain_input or "name" not in raw_domain_input:
            raise SyncPrivacyViolationError("Missing required project fields.")
        payload = {
            "id": str(raw_domain_input["id"]),
            "name": str(raw_domain_input["name"]),
        }
        if "default_model" in raw_domain_input and raw_domain_input["default_model"] is not None:
            payload["default_model"] = str(raw_domain_input["default_model"])
        return payload

    if resource_type == "usage_snapshot":
        extra = set(raw_domain_input.keys()) - _USAGE_SNAPSHOT_KEYS
        if extra:
            raise SyncPrivacyViolationError(
                f"Non-allowlisted usage_snapshot fields: {sorted(extra)}"
            )
        if not _USAGE_SNAPSHOT_KEYS.issubset(raw_domain_input.keys()):
            raise SyncPrivacyViolationError("Missing required usage_snapshot fields.")
        return {
            "surface": str(raw_domain_input["surface"]),
            "month": str(raw_domain_input["month"]),
            "spent_usd": float(raw_domain_input["spent_usd"]),
            "reserved_active_usd": float(raw_domain_input["reserved_active_usd"]),
            "unknown_cost_held_usd": float(raw_domain_input["unknown_cost_held_usd"]),
            "unknown_cost_count": int(raw_domain_input["unknown_cost_count"]),
            "hard_cap_usd": float(raw_domain_input["hard_cap_usd"]),
        }

    raise SyncPrivacyViolationError(f"Unsupported sync resource_type: {resource_type}")


_OUTBOX_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sync_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_type TEXT NOT NULL CHECK (
        resource_type IN ('routing_profile', 'project', 'usage_snapshot')
    ),
    resource_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('PUT', 'DELETE')),
    idempotency_key TEXT NOT NULL UNIQUE,
    envelope_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'pending',
            'inflight',
            'delivered',
            'conflict',
            'reauth_required',
            'terminal_failed'
        )
    ),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0.0,
    last_error TEXT,
    cloud_device_id TEXT,
    installation_id TEXT,
    worker_owner TEXT,
    lease_token TEXT,
    lease_expires_at REAL,
    reconcile_required INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sync_outbox_status_next
    ON sync_outbox (status, next_attempt_at, id);

CREATE INDEX IF NOT EXISTS idx_sync_outbox_resource
    ON sync_outbox (resource_type, resource_id, id);

CREATE TABLE IF NOT EXISTS sync_resource_state (
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    last_synced_revision INTEGER NOT NULL DEFAULT 0,
    last_deleted_at TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (resource_type, resource_id)
);
"""


class DurableSyncOutbox:
    """Bounded, crash-safe SQLite outbox for optional Cloud metadata sync."""

    def __init__(
        self,
        db_path: Path,
        *,
        max_pending_items: int = 500,
        max_attempts: int = 5,
        base_backoff_s: float = 0.5,
        max_backoff_s: float = 30.0,
        replay_safety_horizon_s: float = DEFAULT_REPLAY_SAFETY_HORIZON_S,
        max_retry_age_s: float = DEFAULT_MAX_RETRY_AGE_S,
        lease_ttl_s: float = 60.0,
        worker_id: str | None = None,
    ) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_pending_items = max_pending_items
        self.max_attempts = max_attempts
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s
        self.replay_safety_horizon_s = replay_safety_horizon_s
        self.max_retry_age_s = max_retry_age_s
        self.lease_ttl_s = lease_ttl_s
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self._lock = threading.Lock()
        self._envelope_validator = build_validator("sync-envelope.schema.json", verify=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(_OUTBOX_SCHEMA_SQL)
            cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(sync_outbox)").fetchall()
            }
            for col_name, col_def in (
                ("cloud_device_id", "TEXT"),
                ("installation_id", "TEXT"),
                ("worker_owner", "TEXT"),
                ("lease_token", "TEXT"),
                ("lease_expires_at", "REAL"),
                ("reconcile_required", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE sync_outbox ADD COLUMN {col_name} {col_def}")
            conn.commit()

    def recover_inflight(self, *, now: float | None = None) -> int:
        """Reset stranded inflight items (or expired worker leases) back to pending."""
        effective_now = now if now is not None else time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE sync_outbox SET status = 'pending', worker_owner = NULL, "
                "lease_token = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE status = 'inflight' AND (lease_expires_at IS NULL OR lease_expires_at <= ?)",
                (effective_now, effective_now),
            )
            conn.commit()
            return cur.rowcount

    def get_resource_revision(self, resource_type: AllowedResourceType, resource_id: str) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT last_synced_revision FROM sync_resource_state "
                "WHERE resource_type = ? AND resource_id = ?",
                (resource_type, resource_id),
            ).fetchone()
            return int(row["last_synced_revision"]) if row else 0

    def enqueue(
        self,
        *,
        resource_type: AllowedResourceType,
        resource_id: str,
        operation: OutboxOperation,
        raw_domain_input: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        cloud_device_id: str | None = None,
        installation_id: str | None = None,
        now: float | None = None,
    ) -> OutboxItem:
        """Validate allowlisted payload, enforce capacity, and persist durable outbox entry."""
        if operation == "PUT":
            if raw_domain_input is None:
                raise SyncPrivacyViolationError("PUT operation requires raw_domain_input.")
            payload = serialize_allowlisted_payload(resource_type, raw_domain_input)
        else:
            payload = {}

        idem_key = idempotency_key or f"gw-{uuid.uuid4().hex}"
        now_iso = _utc_iso_now()
        envelope: dict[str, Any] = {
            "contract_version": "1.0.0",
            "resource_type": resource_type,
            "resource_id": resource_id,
            "revision": 1,
            "updated_at": now_iso,
            "deleted_at": now_iso if operation == "DELETE" else None,
            "origin": "gateway",
            "idempotency_key": idem_key,
            "payload": payload,
        }
        if operation == "PUT":
            self._envelope_validator.validate(envelope)

        envelope_json = json.dumps({"origin": "gateway", "payload": payload}, separators=(",", ":"))
        effective_now = now if now is not None else time.time()

        with self._lock, self._connect() as conn:
            pending_count = conn.execute(
                "SELECT COUNT(*) AS c FROM sync_outbox WHERE status IN ('pending', 'inflight')"
            ).fetchone()["c"]
            if int(pending_count) >= self.max_pending_items:
                raise OutboxCapacityError(
                    f"Sync outbox capacity reached ({self.max_pending_items} pending items)."
                )

            cur = conn.execute(
                """
                INSERT INTO sync_outbox (
                    resource_type, resource_id, operation, idempotency_key,
                    envelope_json, status, attempt_count, next_attempt_at,
                    last_error, cloud_device_id, installation_id,
                    worker_owner, lease_expires_at,
                    reconcile_required, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, NULL, ?, ?, NULL, NULL, 0, ?, ?)
                """,
                (
                    resource_type,
                    resource_id,
                    operation,
                    idem_key,
                    envelope_json,
                    effective_now,
                    cloud_device_id,
                    installation_id,
                    effective_now,
                    effective_now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM sync_outbox WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            conn.commit()
            return self._row_to_item(row)

    def list_items(self, *, status: OutboxStatus | None = None) -> list[OutboxItem]:
        with self._lock, self._connect() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM sync_outbox WHERE status = ? ORDER BY id ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM sync_outbox ORDER BY id ASC").fetchall()
            return [self._row_to_item(r) for r in rows]

    def retry_terminal(self, item_id: int, *, now: float | None = None) -> bool:
        """Re-queue terminal_failed/conflict item; forces GET reconciliation if attempted."""
        effective_now = now if now is not None else time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT status, attempt_count, idempotency_key FROM sync_outbox "
                "WHERE id = ? AND status IN ('terminal_failed', 'conflict')",
                (item_id,),
            ).fetchone()
            if row is None:
                return False
            needs_reconcile = int(row["attempt_count"]) >= 1 or row["status"] == "conflict"
            next_key = str(row["idempotency_key"]) if needs_reconcile else f"gw-{uuid.uuid4().hex}"
            cur = conn.execute(
                """
                UPDATE sync_outbox
                SET status = 'pending',
                    idempotency_key = ?,
                    attempt_count = 0,
                    next_attempt_at = ?,
                    last_error = NULL,
                    worker_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL,
                    reconcile_required = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ('terminal_failed', 'conflict')
                """,
                (next_key, effective_now, 1 if needs_reconcile else 0, effective_now, item_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def prune_terminal(self, *, older_than_seconds: float = 86400.0) -> int:
        cutoff = time.time() - older_than_seconds
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM sync_outbox
                WHERE status IN ('delivered', 'conflict', 'terminal_failed')
                  AND updated_at <= ?
                """,
                (cutoff,),
            )
            conn.commit()
            return cur.rowcount

    def _claim_next_due(self, *, now: float) -> OutboxItem | None:
        """Atomically claim oldest due item (head-of-line per resource) with worker lease."""
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT * FROM sync_outbox
                WHERE status IN ('pending', 'inflight')
                ORDER BY id ASC
                """
            ).fetchall()
            blocked_resources: set[tuple[str, str]] = set()
            for r in rows:
                res_key = (r["resource_type"], r["resource_id"])
                if res_key in blocked_resources:
                    continue
                if r["status"] == "inflight":
                    lease_exp = r["lease_expires_at"]
                    if lease_exp is not None and float(lease_exp) > now:
                        blocked_resources.add(res_key)
                        continue
                if float(r["next_attempt_at"]) <= now:
                    lease_until = now + self.lease_ttl_s
                    lease_tok = uuid.uuid4().hex
                    cur = conn.execute(
                        "UPDATE sync_outbox SET status = 'inflight', worker_owner = ?, "
                        "lease_token = ?, lease_expires_at = ?, updated_at = ? "
                        "WHERE id = ? AND status IN ('pending', 'inflight')",
                        (self.worker_id, lease_tok, lease_until, now, r["id"]),
                    )
                    if cur.rowcount == 0:
                        conn.rollback()
                        return None
                    updated = conn.execute(
                        "SELECT * FROM sync_outbox WHERE id = ?", (r["id"],)
                    ).fetchone()
                    conn.commit()
                    return self._row_to_item(updated)
                blocked_resources.add(res_key)
            conn.commit()
            return None

    def _rotate_item_idempotency_key(self, item: OutboxItem, *, now: float) -> OutboxItem:
        new_key = f"gw-{uuid.uuid4().hex}"
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE sync_outbox SET idempotency_key = ?, reconcile_required = 0, "
                "updated_at = ? WHERE id = ? AND worker_owner = ? AND lease_token = ?",
                (new_key, now, item.id, self.worker_id, item.lease_token),
            )
            row = conn.execute("SELECT * FROM sync_outbox WHERE id = ?", (item.id,)).fetchone()
            conn.commit()
            return self._row_to_item(row)

    def _mark_delivered(
        self, item: OutboxItem, *, revision: int, deleted_at: str | None, now: float
    ) -> None:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE sync_outbox SET status = 'delivered', last_error = NULL, "
                "worker_owner = NULL, lease_token = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE id = ? AND worker_owner = ? AND lease_token = ?",
                (now, item.id, self.worker_id, item.lease_token),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return
            conn.execute(
                """
                INSERT INTO sync_resource_state (
                    resource_type, resource_id, last_synced_revision,
                    last_deleted_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (resource_type, resource_id) DO UPDATE SET
                    last_synced_revision = excluded.last_synced_revision,
                    last_deleted_at = excluded.last_deleted_at,
                    updated_at = excluded.updated_at
                """,
                (item.resource_type, item.resource_id, revision, deleted_at, now),
            )
            conn.commit()

    def _mark_retry_or_terminal(
        self,
        item: OutboxItem,
        *,
        status: OutboxStatus,
        error: str,
        now: float,
        retry_after_s: float | None = None,
    ) -> None:
        attempts = item.attempt_count + 1
        if status == "pending":
            if (now - item.created_at) >= self.max_retry_age_s:
                final_status: OutboxStatus = "terminal_failed"
                error = f"max_retry_age_exceeded:{error}"
                next_at = now
            elif attempts >= self.max_attempts:
                final_status = "terminal_failed"
                next_at = now
            else:
                final_status = "pending"
                if retry_after_s is not None:
                    delay = max(self.base_backoff_s, min(self.max_backoff_s, retry_after_s))
                else:
                    delay = min(self.max_backoff_s, self.base_backoff_s * (2 ** (attempts - 1)))
                jitter = random.uniform(0.0, delay * 0.25)
                next_at = now + delay + jitter
        else:
            final_status = status
            next_at = now

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE sync_outbox
                SET status = ?, attempt_count = ?, next_attempt_at = ?,
                    last_error = ?, worker_owner = NULL, lease_token = NULL,
                    lease_expires_at = NULL, updated_at = ?
                WHERE id = ? AND worker_owner = ? AND lease_token = ?
                """,
                (
                    final_status,
                    attempts,
                    next_at,
                    error[:500],
                    now,
                    item.id,
                    self.worker_id,
                    item.lease_token,
                ),
            )
            conn.commit()

    @staticmethod
    def _parse_retry_after(resp: httpx.Response) -> float | None:
        raw = resp.headers.get("retry-after", "").strip()
        if not raw:
            return None
        try:
            val = float(raw)
        except ValueError:
            return None
        return val if val >= 0.0 else None

    def flush_once(
        self,
        *,
        data_dir: Path,
        vault: CredentialVault | None = None,
        client: httpx.Client | None = None,
        now: float | None = None,
    ) -> dict[str, int]:
        """Deliver due outbox items to Cloud using device bearer auth."""
        meta_file = _metadata_path(data_dir)
        if not meta_file.exists():
            return {"delivered": 0, "retried": 0, "conflicts": 0, "reauth": 0, "failed": 0}

        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if meta.get("reauthorization_required"):
            return {"delivered": 0, "retried": 0, "conflicts": 0, "reauth": 0, "failed": 0}

        active_vault = vault or select_credential_vault(data_dir)
        token = active_vault.get_secret(_vault_account(meta["installation_id"]))
        if not token:
            raise DeviceReauthorizationRequiredError("Missing device credential in vault.")

        cloud_url = str(meta["cloud_url"]).rstrip("/")
        current_device_id = str(meta.get("cloud_device_id", ""))
        current_install_id = str(meta.get("installation_id", ""))
        effective_now = now if now is not None else time.time()
        counts = {"delivered": 0, "retried": 0, "conflicts": 0, "reauth": 0, "failed": 0}
        owns_client = client is None
        http = client or httpx.Client(timeout=10.0)
        try:
            while True:
                item = self._claim_next_due(now=effective_now)
                if item is None:
                    break
                # Clamp against persisted timestamps and flag clock rollbacks for reconciliation
                clock_rollback = effective_now < item.updated_at or effective_now < item.created_at
                item_now = max(effective_now, item.updated_at, item.created_at)

                # R03: Reject cross-account / cross-device queued mutations fail-closed
                if (
                    item.cloud_device_id is not None and item.cloud_device_id != current_device_id
                ) or (
                    item.installation_id is not None and item.installation_id != current_install_id
                ):
                    self._mark_retry_or_terminal(
                        item,
                        status="terminal_failed",
                        error="account_or_device_mismatch",
                        now=effective_now,
                    )
                    counts["failed"] += 1
                    continue

                if (item_now - item.created_at) >= self.max_retry_age_s:
                    self._mark_retry_or_terminal(
                        item,
                        status="terminal_failed",
                        error="max_retry_age_exceeded",
                        now=item_now,
                    )
                    counts["failed"] += 1
                    continue

                rev = self.get_resource_revision(item.resource_type, item.resource_id)
                url = f"{cloud_url}/api/sync/{item.resource_type}/{item.resource_id}"

                # R01: Beyond replay horizon, clock rollback, or terminal retry -> GET first
                if item.reconcile_required or (
                    item.attempt_count >= 1
                    and (
                        clock_rollback
                        or (item_now - item.created_at) >= self.replay_safety_horizon_s
                    )
                ):
                    try:
                        rec_resp = http.get(url, headers={"Authorization": f"Bearer {token}"})
                    except httpx.TransportError as exc:
                        self._mark_retry_or_terminal(
                            item,
                            status="pending",
                            error=f"reconcile_transport:{exc}",
                            now=effective_now,
                        )
                        counts["retried"] += 1
                        continue

                    if rec_resp.status_code == 401:
                        self._mark_retry_or_terminal(
                            item,
                            status="reauth_required",
                            error="http_401_unauthorized",
                            now=effective_now,
                        )
                        meta["reauthorization_required"] = True
                        meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                        counts["reauth"] += 1
                        continue

                    if rec_resp.status_code == 200:
                        rec_body = rec_resp.json()
                        if rec_body.get("idempotency_key") == item.idempotency_key:
                            self._mark_delivered(
                                item,
                                revision=int(rec_body.get("revision", rev + 1)),
                                deleted_at=rec_body.get("deleted_at"),
                                now=effective_now,
                            )
                            counts["delivered"] += 1
                            continue
                        if int(rec_body.get("revision", 0)) != rev:
                            self._mark_retry_or_terminal(
                                item,
                                status="conflict",
                                error="reconciliation_required:cloud_diverged",
                                now=effective_now,
                            )
                            counts["conflicts"] += 1
                            continue
                    elif rec_resp.status_code != 404 or rev > 0:
                        self._mark_retry_or_terminal(
                            item,
                            status="conflict",
                            error=f"reconcile_http_{rec_resp.status_code}",
                            now=effective_now,
                        )
                        counts["conflicts"] += 1
                        continue

                    item = self._rotate_item_idempotency_key(item, now=effective_now)

                headers: dict[str, str] = {
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": item.idempotency_key,
                }
                if rev > 0 or item.operation == "DELETE":
                    headers["If-Match"] = f'"{rev}"'

                try:
                    if item.operation == "PUT":
                        headers["Content-Type"] = "application/json"
                        resp = http.put(url, headers=headers, content=item.envelope_json)
                    else:
                        resp = http.delete(url, headers=headers)
                except httpx.TransportError as exc:
                    self._mark_retry_or_terminal(
                        item, status="pending", error=f"transport:{exc}", now=effective_now
                    )
                    counts["retried"] += 1
                    continue

                if resp.status_code in (200, 201):
                    body = resp.json()
                    new_rev = int(body.get("revision", rev + 1))
                    self._mark_delivered(
                        item,
                        revision=new_rev,
                        deleted_at=body.get("deleted_at"),
                        now=effective_now,
                    )
                    counts["delivered"] += 1
                elif resp.status_code in (429, 502, 503, 504):
                    retry_after = self._parse_retry_after(resp) if resp.status_code == 429 else None
                    self._mark_retry_or_terminal(
                        item,
                        status="pending",
                        error=f"http_{resp.status_code}",
                        now=effective_now,
                        retry_after_s=retry_after,
                    )
                    counts["retried"] += 1
                elif resp.status_code == 401:
                    self._mark_retry_or_terminal(
                        item,
                        status="reauth_required",
                        error="http_401_unauthorized",
                        now=effective_now,
                    )
                    meta["reauthorization_required"] = True
                    meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                    counts["reauth"] += 1
                elif resp.status_code in (409, 412, 428):
                    self._mark_retry_or_terminal(
                        item,
                        status="conflict",
                        error=f"http_{resp.status_code}",
                        now=effective_now,
                    )
                    counts["conflicts"] += 1
                else:
                    self._mark_retry_or_terminal(
                        item,
                        status="terminal_failed",
                        error=f"http_{resp.status_code}",
                        now=effective_now,
                    )
                    counts["failed"] += 1
        finally:
            if owns_client:
                http.close()

        return counts

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> OutboxItem:
        return OutboxItem(
            id=int(row["id"]),
            resource_type=row["resource_type"],
            resource_id=str(row["resource_id"]),
            operation=row["operation"],
            idempotency_key=str(row["idempotency_key"]),
            envelope_json=str(row["envelope_json"]),
            status=row["status"],
            attempt_count=int(row["attempt_count"]),
            next_attempt_at=float(row["next_attempt_at"]),
            last_error=row["last_error"],
            cloud_device_id=row["cloud_device_id"],
            installation_id=row["installation_id"],
            worker_owner=row["worker_owner"],
            lease_token=row["lease_token"],
            lease_expires_at=(
                float(row["lease_expires_at"]) if row["lease_expires_at"] is not None else None
            ),
            reconcile_required=bool(row["reconcile_required"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )
