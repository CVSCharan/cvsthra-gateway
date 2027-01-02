"""Embedded SQLite (WAL mode) FinOps telemetry and budget state store."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id TEXT,
    task_id TEXT,
    repo TEXT,
    mode TEXT,
    role TEXT NOT NULL,
    model TEXT NOT NULL,
    provider TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    status INTEGER NOT NULL DEFAULT 200,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    generation_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(timestamp);
CREATE INDEX IF NOT EXISTS idx_requests_role ON requests(role);

CREATE TABLE IF NOT EXISTS loop_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id TEXT NOT NULL,
    repeat_hash TEXT NOT NULL,
    action TEXT NOT NULL,
    role TEXT,
    model TEXT
);

CREATE TABLE IF NOT EXISTS budget_state (
    month TEXT PRIMARY KEY,
    spent_usd REAL NOT NULL DEFAULT 0.0,
    soft_alert_usd REAL NOT NULL DEFAULT 10.0,
    hard_cap_usd REAL NOT NULL DEFAULT 15.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    model_count INTEGER NOT NULL,
    diff_summary TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    profile TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    applied INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS smoke_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    model TEXT NOT NULL,
    tool_call_ok INTEGER NOT NULL DEFAULT 0,
    diff_edit_ok INTEGER NOT NULL DEFAULT 0,
    json_mode_ok INTEGER NOT NULL DEFAULT 0,
    reasoning_ok INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS alert_events (
    alert_key TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_requests_timestamp ON requests(timestamp);
CREATE INDEX IF NOT EXISTS idx_requests_session ON requests(session_id);
CREATE INDEX IF NOT EXISTS idx_requests_task ON requests(task_id);

CREATE TABLE IF NOT EXISTS budget_reservations (
    id TEXT PRIMARY KEY,
    month TEXT NOT NULL,
    reserved_usd REAL NOT NULL CHECK (reserved_usd >= 0),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_budget_reservations_month ON budget_reservations(month, created_at);
"""


def current_utc_month() -> str:
    """Return current UTC month formatted as YYYY-MM."""
    return datetime.now(timezone.utc).strftime("%Y-%m")


_DB_INIT_LOCK = threading.RLock()


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open an embedded SQLite connection configured with WAL mode."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    mode_row = conn.execute("PRAGMA journal_mode").fetchone()
    if mode_row is None or str(mode_row[0]).lower() != "wal":
        with _DB_INIT_LOCK:
            for attempt in range(5):
                try:
                    conn.execute("PRAGMA journal_mode=WAL;")
                    break
                except sqlite3.OperationalError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_type: str) -> None:
    """Safely add a missing column to an existing SQLite table."""
    cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")


CURRENT_SCHEMA_VERSION = 7

_V2_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS provider_accounts (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    auth_type TEXT NOT NULL CHECK(auth_type IN ('api_key', 'oauth', 'cli_session')),
    billing_class TEXT NOT NULL CHECK(
        billing_class IN (
            'free_inference',
            'promotional_credit',
            'free_trial',
            'byok',
            'local_inference'
        )
    ),
    label TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'disabled', 'revoked')),
    requires_payment_method INTEGER NOT NULL DEFAULT 0 CHECK(requires_payment_method IN (0, 1)),
    expires_at TEXT,
    credential_ref TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual' CHECK(source IN ('env', 'providers_json', 'manual')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_provider_accounts_provider_status
    ON provider_accounts(provider, status);

CREATE TABLE IF NOT EXISTS provider_account_health (
    account_id TEXT PRIMARY KEY REFERENCES provider_accounts(id) ON DELETE CASCADE,
    health_status TEXT NOT NULL DEFAULT 'healthy' CHECK(
        health_status IN ('healthy', 'degraded', 'cooldown', 'auth_error', 'restricted')
    ),
    last_success_at TEXT,
    last_failure_at TEXT,
    cooldown_until TEXT,
    last_error_code INTEGER,
    last_failure_scope TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_account_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL REFERENCES provider_accounts(id) ON DELETE CASCADE,
    window_type TEXT NOT NULL CHECK(window_type IN ('5h', 'daily', 'weekly', 'monthly')),
    used REAL CHECK(used IS NULL OR used >= 0),
    limit_value REAL CHECK(limit_value IS NULL OR limit_value >= 0),
    remaining_value REAL CHECK(remaining_value IS NULL OR remaining_value >= 0),
    rpm_limit INTEGER CHECK(rpm_limit IS NULL OR rpm_limit >= 0),
    rpd_limit INTEGER CHECK(rpd_limit IS NULL OR rpd_limit >= 0),
    resets_at TEXT,
    reset_timezone TEXT,
    confidence TEXT NOT NULL CHECK(confidence IN ('verified', 'estimated', 'manual')),
    source_provenance TEXT NOT NULL DEFAULT 'unknown',
    observed_at TEXT NOT NULL,
    UNIQUE(account_id, window_type)
);

CREATE INDEX IF NOT EXISTS idx_provider_account_usage_acct_window
    ON provider_account_usage(account_id, window_type);

CREATE TABLE IF NOT EXISTS provider_account_capabilities (
    account_id TEXT PRIMARY KEY REFERENCES provider_accounts(id) ON DELETE CASCADE,
    supports_streaming INTEGER CHECK(supports_streaming IN (0, 1)),
    supports_tools INTEGER CHECK(supports_tools IN (0, 1)),
    supports_structured_output INTEGER CHECK(supports_structured_output IN (0, 1)),
    supports_vision INTEGER CHECK(supports_vision IN (0, 1)),
    supports_usage_api INTEGER CHECK(supports_usage_api IN (0, 1)),
    supports_quota_windows INTEGER CHECK(supports_quota_windows IN (0, 1)),
    supports_cancellation INTEGER CHECK(supports_cancellation IN (0, 1)),
    provenance TEXT NOT NULL DEFAULT 'unknown',
    observed_at TEXT,
    updated_at TEXT NOT NULL
);
"""


def get_schema_version(db_path: Path) -> int:
    """Return SQLite PRAGMA user_version for db_path."""
    with get_connection(db_path) as conn:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0


def _apply_v1_schema(conn: sqlite3.Connection) -> None:
    """Execute v1 DDL statements inside the caller's active transaction."""
    for raw_stmt in _SCHEMA_SQL.split(";"):
        stmt = raw_stmt.strip()
        if stmt:
            conn.execute(stmt)
    _ensure_column(conn, "requests", "generation_id", "TEXT")
    conn.execute("PRAGMA user_version = 1")


def _apply_v2_schema(conn: sqlite3.Connection) -> None:
    """Execute v2 provider-intelligence DDL inside the caller's active transaction."""
    for raw_stmt in _V2_SCHEMA_SQL.split(";"):
        stmt = raw_stmt.strip()
        if stmt:
            conn.execute(stmt)
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def _apply_v3_schema(conn: sqlite3.Connection) -> None:
    """Apply additive v3 columns for durable unknown_cost holds and reconciliation."""
    _ensure_column(conn, "budget_reservations", "status", "TEXT NOT NULL DEFAULT 'active'")
    _ensure_column(conn, "budget_reservations", "reconciled_cost_usd", "REAL")
    _ensure_column(conn, "budget_reservations", "reconciled_at", "TEXT")
    _ensure_column(conn, "budget_reservations", "reconciliation_note", "TEXT")
    _ensure_column(conn, "requests", "cost_status", "TEXT NOT NULL DEFAULT 'known'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_budget_reservations_month_status "
        "ON budget_reservations(month, status)"
    )
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def _apply_v4_schema(conn: sqlite3.Connection) -> None:
    """Create benchmark_runs table for Phase 1C Model Benchmark Lab."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            suite_name TEXT NOT NULL,
            model_id TEXT NOT NULL,
            provider_account_id TEXT,
            total_cases INTEGER NOT NULL,
            passed_cases INTEGER NOT NULL,
            pass_rate REAL NOT NULL,
            tool_call_accuracy REAL,
            avg_latency_ms REAL NOT NULL,
            p95_latency_ms REAL NOT NULL,
            total_cost_usd REAL NOT NULL DEFAULT 0.0,
            cost_per_success_usd REAL,
            results_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_benchmark_runs_model_suite
            ON benchmark_runs(model_id, suite_name, created_at);
        """
    )
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def _apply_v5_schema(conn: sqlite3.Connection) -> None:
    """Create Core Local Agent Runtime tables (Phase 1C Sprint 2 / 1C-02)."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_tasks (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            execution_target TEXT NOT NULL DEFAULT 'local_worktree',
            parent_task_id TEXT,
            assigned_agent TEXT NOT NULL DEFAULT 'local-agent',
            assigned_model TEXT NOT NULL DEFAULT 'openrouter/free',
            objective TEXT NOT NULL,
            status TEXT NOT NULL CHECK(
                status IN (
                    'draft', 'queued', 'preparing', 'running', 'needs_input',
                    'awaiting_review', 'completed', 'failed', 'cancelled',
                    'timed_out', 'interrupted'
                )
            ),
            idempotency_key TEXT UNIQUE,
            budget_limit_usd REAL NOT NULL DEFAULT 0.0 CHECK(budget_limit_usd >= 0),
            budget_reserved_usd REAL NOT NULL DEFAULT 0.0 CHECK(budget_reserved_usd >= 0),
            budget_actual_usd REAL CHECK(budget_actual_usd IS NULL OR budget_actual_usd >= 0),
            policy_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_tasks_status_created
            ON agent_tasks(status, created_at);

        CREATE TABLE IF NOT EXISTS agent_runs (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            attempt INTEGER NOT NULL CHECK(attempt >= 1),
            status TEXT NOT NULL CHECK(
                status IN (
                    'preparing', 'running', 'completed', 'failed',
                    'cancelled', 'timed_out', 'interrupted'
                )
            ),
            pid INTEGER,
            process_started_at REAL,
            worker_owner TEXT,
            worktree_path TEXT,
            branch_name TEXT,
            checkpoint_ref TEXT,
            lease_expires_at REAL,
            heartbeat_at REAL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            error_summary TEXT,
            UNIQUE(task_id, attempt)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_runs_task_status
            ON agent_runs(task_id, status);

        CREATE TABLE IF NOT EXISTS agent_events (
            cursor_id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            run_id TEXT REFERENCES agent_runs(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_events_task_cursor
            ON agent_events(task_id, cursor_id);

        CREATE TABLE IF NOT EXISTS agent_approvals (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            run_id TEXT REFERENCES agent_runs(id) ON DELETE CASCADE,
            action_type TEXT NOT NULL CHECK(
                action_type IN (
                    'workspace_write', 'command_exec', 'budget_override', 'checkpoint_rollback'
                )
            ),
            action_summary TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'denied', 'expired')),
            requested_by TEXT NOT NULL,
            decided_by TEXT,
            decision_note TEXT,
            created_at TEXT NOT NULL,
            decided_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_agent_approvals_task_status
            ON agent_approvals(task_id, status);
        """
    )
    conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def _apply_v6_schema(conn: sqlite3.Connection) -> None:
    """Apply v6 Council governance schema additions."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS constitution_ledger (
            version INTEGER PRIMARY KEY,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sha256_hash TEXT NOT NULL,
            parent_version INTEGER,
            changes_summary TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS policy_inheritance_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_agent_id TEXT NOT NULL,
            to_agent_id TEXT NOT NULL,
            inherited_tool_allowances TEXT NOT NULL DEFAULT '[]',
            inherited_tool_denials TEXT NOT NULL DEFAULT '[]',
            inherited_model_allowances TEXT NOT NULL DEFAULT '[]',
            inherited_model_denials TEXT NOT NULL DEFAULT '[]',
            inherited_budget_usd REAL NOT NULL DEFAULT 0.0,
            inherited_runtime_seconds INTEGER,
            applied_at TEXT NOT NULL DEFAULT (datetime('now')),
            source_policy_version INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_policy_inheritance_from_to
            ON policy_inheritance_log(from_agent_id, to_agent_id);

        CREATE TABLE IF NOT EXISTS budget_reconciliation_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id TEXT NOT NULL,
            previous_status TEXT NOT NULL,
            new_status TEXT NOT NULL,
            changed_by TEXT NOT NULL,
            changed_at TEXT NOT NULL DEFAULT (datetime('now')),
            reconciliation_note TEXT,
            old_reserved_usd REAL NOT NULL DEFAULT 0.0,
            new_reserved_usd REAL NOT NULL DEFAULT 0.0
        );
        CREATE INDEX IF NOT EXISTS idx_budget_reconciliation_reservation
            ON budget_reconciliation_audit(reservation_id);

        CREATE TABLE IF NOT EXISTS permission_profiles (
            agent_id TEXT PRIMARY KEY,
            profile_json TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS redirect_records (
            redirect_id TEXT PRIMARY KEY,
            from_task_id TEXT NOT NULL,
            to_agent_id TEXT NOT NULL,
            to_model TEXT NOT NULL,
            reason TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            approved_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS interrupt_records (
            request_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            status TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            confirmed_at TEXT,
            reason TEXT NOT NULL,
            redirect_id TEXT REFERENCES redirect_records(redirect_id)
        );
        CREATE INDEX IF NOT EXISTS idx_interrupt_redirect
            ON interrupt_records(redirect_id);

        CREATE TABLE IF NOT EXISTS schema_migration_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_version INTEGER NOT NULL,
            to_version INTEGER NOT NULL,
            migrated_by TEXT NOT NULL,
            migrated_at TEXT NOT NULL DEFAULT (datetime('now')),
            success INTEGER NOT NULL DEFAULT 1 CHECK(success IN (0, 1)),
            error_note TEXT,
            records_affected INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_schema_migration_versions
            ON schema_migration_audit(from_version, to_version);
        """
    )

    # Governance columns on existing tables (additive, safe)
    _ensure_column(conn, "agent_approvals", "governance_action_type", "TEXT DEFAULT NULL")
    _ensure_column(conn, "budget_reservations", "governance_approved", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_approvals_governance_action "
        "ON agent_approvals(governance_action_type, status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_budget_reservations_governance_approved "
        "ON budget_reservations(governance_approved, month)"
    )
    conn.execute("PRAGMA user_version = 6")


def _apply_v7_schema(conn: sqlite3.Connection) -> None:
    """Apply additive Schema v7 tables for Phase 2A-01 runtime reliability & admission."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quota_reservations (
            reservation_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            task_id TEXT,
            run_id TEXT,
            estimated_units REAL NOT NULL CHECK (estimated_units >= 0),
            status TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            reconciled_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_quota_reservations_account_status "
        "ON quota_reservations(account_id, status, expires_at)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_step_checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            step_index INTEGER NOT NULL,
            step_key TEXT NOT NULL,
            status TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            lease_token TEXT NOT NULL,
            policy_version INTEGER,
            external_ref TEXT,
            result_json TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(task_id, step_key)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_step_checkpoints_task_run "
        "ON agent_step_checkpoints(task_id, run_id, step_index)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS external_op_reconciliations (
            op_id TEXT PRIMARY KEY,
            task_id TEXT,
            run_id TEXT,
            op_type TEXT NOT NULL,
            target_ref TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            outcome TEXT NOT NULL,
            remote_state_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_external_op_reconciliations_idem "
        "ON external_op_reconciliations(op_type, idempotency_key)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reliability_events (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            account_id TEXT,
            task_id TEXT,
            run_id TEXT,
            classification TEXT,
            outcome TEXT NOT NULL,
            detail TEXT NOT NULL,
            latency_ms REAL,
            cost_usd REAL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reliability_events_type_created "
        "ON reliability_events(event_type, created_at)"
    )
    conn.execute("PRAGMA user_version = 7")


def init_db(db_path: Path) -> None:
    """Read schema version before mutation, reject newer DBs, and apply migrations atomically."""
    with _DB_INIT_LOCK:
        conn = get_connection(db_path)
        try:
            version_row = conn.execute("PRAGMA user_version").fetchone()
            version = int(version_row[0]) if version_row is not None else 0
            if version > CURRENT_SCHEMA_VERSION:
                raise RuntimeError(
                    f"Unsupported database schema version {version} > {CURRENT_SCHEMA_VERSION}; "
                    f"upgrade orp-gateway before opening {db_path}"
                )
            if version == CURRENT_SCHEMA_VERSION:
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                if version < 1:
                    _apply_v1_schema(conn)
                if version < 2:
                    _apply_v2_schema(conn)
                if version < 3:
                    _apply_v3_schema(conn)
                if version < 4:
                    _apply_v4_schema(conn)
                if version < 5:
                    _apply_v5_schema(conn)
                if version < 6:
                    _apply_v6_schema(conn)
                if version < 7:
                    _apply_v7_schema(conn)
                conn.execute(
                    """
                    INSERT INTO schema_migration_audit
                    (from_version, to_version, migrated_by, success, records_affected)
                    VALUES (?, ?, 'db.init_db', 1, 0)
                    """,
                    (version, CURRENT_SCHEMA_VERSION),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()


def get_month_spend(
    db_path: Path,
    month: str | None = None,
    soft_alert_usd: float = 10.0,
    hard_cap_usd: float = 15.0,
) -> float:
    """Return current month spend from budget_state, initializing the row if absent."""
    target_month = month or current_utc_month()
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT spent_usd FROM budget_state WHERE month = ?",
            (target_month,),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO budget_state (
                    month, spent_usd, soft_alert_usd, hard_cap_usd, updated_at
                )
                VALUES (?, 0.0, ?, ?, ?)
                """,
                (target_month, soft_alert_usd, hard_cap_usd, now_iso),
            )
            return 0.0
        return round(float(row["spent_usd"]), 6)


def reserve_budget(
    db_path: Path,
    *,
    amount_usd: float,
    soft_alert_usd: float,
    hard_cap_usd: float,
    month: str | None = None,
) -> str | None:
    """Atomically reserve budget headroom for one in-flight request.

    Runs under ``BEGIN IMMEDIATE`` so concurrent requests serialize: the check sees
    committed spend plus other in-flight reservations, never a stale read. Returns a
    reservation id, or ``None`` when ``spend + reserved + amount`` would exceed the cap.
    """
    target_month = month or current_utc_month()
    amount = max(0.0, float(amount_usd))
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    reservation_id = uuid.uuid4().hex
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT spent_usd FROM budget_state WHERE month = ?", (target_month,)
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO budget_state (
                    month, spent_usd, soft_alert_usd, hard_cap_usd, updated_at
                )
                VALUES (?, 0.0, ?, ?, ?)
                """,
                (target_month, soft_alert_usd, hard_cap_usd, now_iso),
            )
            spent = 0.0
        else:
            spent = float(row["spent_usd"])
        reserved = conn.execute(
            "SELECT COALESCE(SUM(reserved_usd), 0) FROM budget_reservations "
            "WHERE month = ? AND status IN ('active', 'dispatched', 'unknown_cost')",
            (target_month,),
        ).fetchone()[0]
        if spent + float(reserved) + amount > hard_cap_usd:
            conn.rollback()
            return None
        conn.execute(
            "INSERT INTO budget_reservations (id, month, reserved_usd, status, created_at) "
            "VALUES (?, ?, ?, 'active', ?)",
            (reservation_id, target_month, amount, now_iso),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return reservation_id


def release_budget_reservation(db_path: Path, reservation_id: str | None) -> None:
    """Drop an in-flight reservation once its request has completed or failed."""
    if not reservation_id:
        return
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM budget_reservations WHERE id = ?", (reservation_id,))


def mark_reservation_dispatched(db_path: Path, reservation_id: str | None) -> None:
    """Persist durable 'dispatched' state before submitting upstream request (crash-safe)."""
    if not reservation_id:
        return
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE budget_reservations SET status = 'dispatched' "
            "WHERE id = ? AND status = 'active'",
            (reservation_id,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_reservation_unknown_cost(
    db_path: Path, reservation_id: str | None, *, note: str = "ambiguous_execution"
) -> None:
    """Transition an active/dispatched reservation to durable unknown_cost."""
    if not reservation_id:
        return
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'unknown_cost', reconciliation_note = ?
            WHERE id = ? AND status IN ('active', 'dispatched')
            """,
            (note[:500], reservation_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def reconcile_budget_reservation(
    db_path: Path,
    reservation_id: str,
    *,
    actual_cost_usd: float,
    note: str = "manual_reconciliation",
    soft_alert_usd: float = 10.0,
    hard_cap_usd: float = 15.0,
) -> bool:
    """Idempotently settle an active or unknown_cost reservation to actual_cost_usd."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    actual = max(0.0, round(float(actual_cost_usd), 6))
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT month, status FROM budget_reservations WHERE id = ?",
            (reservation_id,),
        ).fetchone()
        if row is None or str(row["status"]) not in {"active", "dispatched", "unknown_cost"}:
            conn.rollback()
            return False
        target_month = str(row["month"])
        conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'reconciled',
                reconciled_cost_usd = ?,
                reconciled_at = ?,
                reconciliation_note = ?
            WHERE id = ?
            """,
            (actual, now_iso, note[:500], reservation_id),
        )
        conn.execute(
            """
            INSERT INTO budget_state (month, spent_usd, soft_alert_usd, hard_cap_usd, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(month) DO UPDATE SET
                spent_usd = ROUND(budget_state.spent_usd + excluded.spent_usd, 6),
                updated_at = excluded.updated_at
            """,
            (target_month, actual, soft_alert_usd, hard_cap_usd, now_iso),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def prune_stale_budget_reservations(db_path: Path, *, older_than_seconds: int = 3600) -> int:
    """Delete only stale active (undispatched) reservations; never expire unknown_cost holds."""
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=older_than_seconds)).isoformat()
    with get_connection(db_path) as conn:
        try:
            cur = conn.execute(
                "DELETE FROM budget_reservations WHERE status = 'active' AND created_at < ?",
                (cutoff,),
            )
        except sqlite3.OperationalError:
            return 0
        return cur.rowcount or 0


def update_budget_limits(
    db_path: Path,
    *,
    soft_alert_usd: float,
    hard_cap_usd: float,
    month: str | None = None,
) -> dict[str, Any]:
    """Update soft/hard monthly budget limits without resetting spent_usd."""
    target_month = month or current_utc_month()
    spent = get_month_spend(
        db_path,
        month=target_month,
        soft_alert_usd=soft_alert_usd,
        hard_cap_usd=hard_cap_usd,
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE budget_state
            SET soft_alert_usd = ?, hard_cap_usd = ?, updated_at = ?
            WHERE month = ?
            """,
            (soft_alert_usd, hard_cap_usd, now_iso, target_month),
        )
    return {
        "month": target_month,
        "spent_usd": spent,
        "soft_alert_usd": soft_alert_usd,
        "hard_cap_usd": hard_cap_usd,
    }


def record_request(
    db_path: Path,
    *,
    role: str,
    model: str,
    provider: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: int = 0,
    status: int = 200,
    fallback_used: bool = False,
    session_id: str | None = None,
    task_id: str | None = None,
    repo: str | None = None,
    mode: str | None = None,
    generation_id: str | None = None,
    soft_alert_usd: float = 10.0,
    hard_cap_usd: float = 15.0,
    cost_status: str = "known",
) -> None:
    """Insert metadata-only request record and update monthly budget_state."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    month = now_iso[:7]
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO requests (
                timestamp, session_id, task_id, repo, mode, role, model, provider,
                prompt_tokens, completion_tokens, cached_tokens, cost_usd,
                latency_ms, status, fallback_used, generation_id, cost_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                session_id,
                task_id,
                repo,
                mode,
                role,
                model,
                provider,
                prompt_tokens,
                completion_tokens,
                cached_tokens,
                cost_usd,
                latency_ms,
                status,
                1 if fallback_used else 0,
                generation_id,
                cost_status,
            ),
        )
        conn.execute(
            """
            INSERT INTO budget_state (month, spent_usd, soft_alert_usd, hard_cap_usd, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(month) DO UPDATE SET
                spent_usd = ROUND(budget_state.spent_usd + excluded.spent_usd, 6),
                soft_alert_usd = excluded.soft_alert_usd,
                hard_cap_usd = excluded.hard_cap_usd,
                updated_at = excluded.updated_at
            """,
            (month, cost_usd, soft_alert_usd, hard_cap_usd, now_iso),
        )


def get_spend_summary(
    db_path: Path,
    month: str | None = None,
    soft_alert_usd: float = 10.0,
    hard_cap_usd: float = 15.0,
) -> dict[str, Any]:
    """Return FinOps spend summary and breakdowns by role and model for a month."""
    target_month = month or current_utc_month()
    spent = get_month_spend(
        db_path,
        month=target_month,
        soft_alert_usd=soft_alert_usd,
        hard_cap_usd=hard_cap_usd,
    )
    like_prefix = f"{target_month}%"
    with get_connection(db_path) as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total_requests,
                COALESCE(SUM(prompt_tokens), 0) AS total_prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS total_completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS total_cached_tokens
            FROM requests
            WHERE timestamp LIKE ?
            """,
            (like_prefix,),
        ).fetchone()
        by_role = [
            dict(r)
            for r in conn.execute(
                """
                SELECT role, COUNT(*) AS requests, ROUND(SUM(cost_usd), 6) AS cost_usd,
                       SUM(cached_tokens) AS cached_tokens
                FROM requests
                WHERE timestamp LIKE ?
                GROUP BY role
                ORDER BY cost_usd DESC
                """,
                (like_prefix,),
            ).fetchall()
        ]
        by_model = [
            dict(r)
            for r in conn.execute(
                """
                SELECT model, COUNT(*) AS requests, ROUND(SUM(cost_usd), 6) AS cost_usd,
                       SUM(cached_tokens) AS cached_tokens
                FROM requests
                WHERE timestamp LIKE ?
                GROUP BY model
                ORDER BY cost_usd DESC
                """,
                (like_prefix,),
            ).fetchall()
        ]

    return {
        "month": target_month,
        "spent_usd": spent,
        "soft_alert_usd": soft_alert_usd,
        "hard_cap_usd": hard_cap_usd,
        "total_requests": int(totals["total_requests"]),
        "total_prompt_tokens": int(totals["total_prompt_tokens"]),
        "total_completion_tokens": int(totals["total_completion_tokens"]),
        "total_cached_tokens": int(totals["total_cached_tokens"]),
        "by_role": by_role,
        "by_model": by_model,
    }


def record_loop_event(
    db_path: Path,
    *,
    session_id: str,
    repeat_hash: str,
    action: str,
    role: str | None = None,
    model: str | None = None,
) -> None:
    """Persist a loop-detection escalation or halt event in SQLite."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO loop_events (timestamp, session_id, repeat_hash, action, role, model)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (now_iso, session_id, repeat_hash, action, role, model),
        )


def record_catalog_snapshot(db_path: Path, *, model_count: int, diff_summary: str) -> None:
    """Persist a model catalog sync summary in SQLite."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO catalog_snapshots (timestamp, model_count, diff_summary)
            VALUES (?, ?, ?)
            """,
            (now_iso, model_count, diff_summary),
        )


def record_profile_history(
    db_path: Path,
    *,
    profile: str,
    change_summary: str,
    applied: bool,
) -> None:
    """Persist a profile update proposal or applied change in SQLite."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO profile_history (timestamp, profile, change_summary, applied)
            VALUES (?, ?, ?, ?)
            """,
            (now_iso, profile, change_summary, 1 if applied else 0),
        )


def record_smoke_run(
    db_path: Path,
    *,
    model: str,
    tool_call_ok: bool,
    diff_edit_ok: bool,
    json_mode_ok: bool,
    reasoning_ok: bool,
) -> bool:
    """Persist 4-case smoke test results in SQLite and return overall pass boolean."""
    init_db(db_path)
    passed = tool_call_ok and diff_edit_ok and json_mode_ok and reasoning_ok
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO smoke_runs (
                timestamp, model, tool_call_ok, diff_edit_ok,
                json_mode_ok, reasoning_ok, passed
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                model,
                1 if tool_call_ok else 0,
                1 if diff_edit_ok else 0,
                1 if json_mode_ok else 0,
                1 if reasoning_ok else 0,
                1 if passed else 0,
            ),
        )
    return passed


def has_passed_smoke_run(db_path: Path, model: str) -> bool:
    """Return True if the model has at least one passing smoke_runs record."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT passed FROM smoke_runs WHERE model = ? ORDER BY id DESC LIMIT 1",
            (model,),
        ).fetchone()
    return bool(row and row["passed"] == 1)


def get_recent_events(db_path: Path, limit: int = 50) -> dict[str, Any]:
    """Return recent metadata-only requests, loop_events, smoke_runs, and catalog_snapshots."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        reqs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, timestamp, session_id, mode, role, model, provider,
                       prompt_tokens, completion_tokens, cached_tokens, cost_usd,
                       latency_ms, status, fallback_used
                FROM requests
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        ]
        loops = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, timestamp, session_id, repeat_hash, action, role, model
                FROM loop_events
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        ]
        smokes = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, timestamp, model, tool_call_ok, diff_edit_ok,
                       json_mode_ok, reasoning_ok, passed
                FROM smoke_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        ]
        snapshots = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, timestamp, model_count, diff_summary
                FROM catalog_snapshots
                ORDER BY id DESC
                LIMIT 10
                """
            ).fetchall()
        ]
    return {
        "requests": reqs,
        "loop_events": loops,
        "smoke_runs": smokes,
        "catalog_snapshots": snapshots,
    }


def get_model_outcome_stats(db_path: Path, role: str) -> dict[str, dict[str, float]]:
    """Aggregate per-model request outcomes and loop counts for a routing role."""
    init_db(db_path)
    stats: dict[str, dict[str, float]] = {}
    with get_connection(db_path) as conn:
        req_rows = conn.execute(
            """
            SELECT model,
                   COUNT(*) AS pulls,
                   SUM(CASE WHEN status >= 200 AND status < 300 THEN 1 ELSE 0 END) AS successes,
                   SUM(fallback_used) AS fallbacks,
                   COALESCE(AVG(cost_usd), 0.0) AS avg_cost
            FROM requests
            WHERE role = ?
            GROUP BY model
            """,
            (role,),
        ).fetchall()
        for row in req_rows:
            stats[str(row["model"])] = {
                "pulls": float(row["pulls"]),
                "successes": float(row["successes"] or 0),
                "fallbacks": float(row["fallbacks"] or 0),
                "avg_cost": float(row["avg_cost"] or 0.0),
                "loops": 0.0,
            }

        loop_rows = conn.execute(
            """
            SELECT model, COUNT(*) AS loops
            FROM loop_events
            WHERE role = ?
            GROUP BY model
            """,
            (role,),
        ).fetchall()
        for row in loop_rows:
            mid = str(row["model"] or "")
            if mid in stats:
                stats[mid]["loops"] = float(row["loops"] or 0)
    return stats


def record_alert_once(db_path: Path, alert_key: str, message: str) -> bool:
    """Record an alert key if not already sent; return True only on first occurrence."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO alert_events (alert_key, timestamp, message)
            VALUES (?, ?, ?)
            """,
            (alert_key, now_iso, message),
        )
        return cur.rowcount == 1


def get_daily_analytics(db_path: Path, days: int = 14) -> list[dict[str, Any]]:
    """Aggregate daily spend, token counts, cache-hit %, fallbacks, and loop events."""
    init_db(db_path)
    safe_days = max(1, min(days, 90))
    with get_connection(db_path) as conn:
        req_rows = conn.execute(
            """
            SELECT substr(timestamp, 1, 10) AS day,
                   COUNT(*) AS requests,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                   COALESCE(SUM(fallback_used), 0) AS fallbacks
            FROM requests
            GROUP BY day
            ORDER BY day DESC
            LIMIT ?
            """,
            (safe_days,),
        ).fetchall()
        loop_rows = conn.execute(
            """
            SELECT substr(timestamp, 1, 10) AS day, COUNT(*) AS loops
            FROM loop_events
            GROUP BY day
            """
        ).fetchall()

    loops_by_day = {str(r["day"]): int(r["loops"]) for r in loop_rows}
    result: list[dict[str, Any]] = []
    for r in reversed(req_rows):
        day = str(r["day"])
        prompt_tok = int(r["prompt_tokens"])
        cached_tok = int(r["cached_tokens"])
        cache_pct = round((cached_tok / prompt_tok) * 100.0, 1) if prompt_tok > 0 else 0.0
        result.append(
            {
                "date": day,
                "requests": int(r["requests"]),
                "cost_usd": float(r["cost_usd"]),
                "prompt_tokens": prompt_tok,
                "completion_tokens": int(r["completion_tokens"]),
                "cached_tokens": cached_tok,
                "cache_hit_pct": cache_pct,
                "fallbacks": int(r["fallbacks"]),
                "loops": loops_by_day.get(day, 0),
            }
        )
    return result


def get_task_spend_map(db_path: Path) -> dict[str, dict[str, Any]]:
    """Return total requests and spend grouped by task_id for parallel worktrees."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT task_id,
                   COUNT(*) AS requests,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd
            FROM requests
            WHERE task_id IS NOT NULL AND task_id != ''
            GROUP BY task_id
            """
        ).fetchall()
    return {
        str(r["task_id"]): {"requests": int(r["requests"]), "cost_usd": float(r["cost_usd"])}
        for r in rows
    }


def _ledger_where(
    *,
    days: int | None = 60,
    role: str | None = None,
    search: str | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if days is not None and days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        clauses.append("timestamp >= ?")
        params.append(cutoff)
    if role:
        clauses.append("role = ?")
        params.append(role)
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(model LIKE ? OR role LIKE ? OR COALESCE(generation_id, '') LIKE ?)")
        params.extend([like, like, like])
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def get_request_ledger(
    db_path: Path,
    *,
    limit: int = 100,
    offset: int = 0,
    days: int | None = 60,
    role: str | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    """Return paginated per-request FinOps ledger rows and window totals."""
    init_db(db_path)
    safe_limit = max(1, min(limit, 500))
    safe_offset = max(0, offset)
    where_sql, params = _ledger_where(days=days, role=role, search=search)
    with get_connection(db_path) as conn:
        agg = conn.execute(
            f"""
            SELECT COUNT(*) AS total,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS window_cost_usd,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(cached_tokens), 0) AS cached_tokens
            FROM requests {where_sql}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT id, timestamp, session_id, task_id, role, model, provider,
                   prompt_tokens, completion_tokens, cached_tokens, cost_usd,
                   latency_ms, status, fallback_used, generation_id
            FROM requests {where_sql}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, safe_limit, safe_offset],
        ).fetchall()
    return {
        "total": int(agg["total"]),
        "window_cost_usd": float(agg["window_cost_usd"]),
        "prompt_tokens": int(agg["prompt_tokens"]),
        "completion_tokens": int(agg["completion_tokens"]),
        "cached_tokens": int(agg["cached_tokens"]),
        "items": [dict(r) for r in rows],
    }


def export_request_ledger(db_path: Path, *, days: int | None = 60) -> list[dict[str, Any]]:
    """Return all ledger rows in the retention window for CSV/JSON export."""
    return get_request_ledger(db_path, limit=500, offset=0, days=days)["items"]


def delete_request_rows(
    db_path: Path,
    *,
    ids: list[int] | None = None,
    older_than_days: int | None = None,
) -> int:
    """Delete selected or expired request rows while keeping budget_state intact."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        if ids:
            clean_ids = [int(i) for i in ids]
            placeholders = ",".join("?" for _ in clean_ids)
            cur = conn.execute(f"DELETE FROM requests WHERE id IN ({placeholders})", clean_ids)
            return cur.rowcount
        if older_than_days is not None and older_than_days >= 0:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
            cur = conn.execute("DELETE FROM requests WHERE timestamp < ?", (cutoff,))
            return cur.rowcount
    return 0


def list_chat_sessions(db_path: Path, *, limit: int = 25) -> list[dict[str, Any]]:
    """List persisted chat sessions ordered by most recently updated."""
    init_db(db_path)
    safe_limit = max(1, min(limit, 100))
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.title, s.model, s.created_at, s.updated_at,
                   COUNT(m.id) AS message_count
            FROM chat_sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.id
            GROUP BY s.id
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_chat_session(db_path: Path, session_id: str) -> dict[str, Any] | None:
    """Return a single chat session with its ordered messages."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        session = conn.execute(
            "SELECT id, title, model, created_at, updated_at FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if session is None:
            return None
        messages = conn.execute(
            """
            SELECT id, role, content, meta, created_at
            FROM chat_messages
            WHERE session_id = ?
            ORDER BY id ASC
            """,
            (session_id,),
        ).fetchall()
    return {**dict(session), "messages": [dict(m) for m in messages]}


def upsert_chat_session(
    db_path: Path,
    *,
    session_id: str,
    title: str,
    model: str,
    max_sessions: int = 25,
) -> dict[str, Any]:
    """Create or update a chat session and prune oldest sessions beyond max_sessions."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    clean_title = (title or "New Chat").strip()[:80] or "New Chat"
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO chat_sessions (id, title, model, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                model = excluded.model,
                updated_at = excluded.updated_at
            """,
            (session_id, clean_title, model, now_iso, now_iso),
        )
        if max_sessions > 0:
            conn.execute(
                """
                DELETE FROM chat_sessions
                WHERE id NOT IN (
                    SELECT id FROM chat_sessions ORDER BY updated_at DESC LIMIT ?
                )
                """,
                (max_sessions,),
            )
    return get_chat_session(db_path, session_id) or {"id": session_id, "title": clean_title}


def append_chat_message(
    db_path: Path,
    *,
    session_id: str,
    role: str,
    content: str,
    meta: str | None = None,
    model: str = "router/auto",
    title: str | None = None,
    max_sessions: int = 25,
    max_messages: int = 100,
) -> dict[str, Any]:
    """Append a message to a chat session, auto-creating and bounding storage."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id, title FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if existing is None:
            auto_title = (title or content.strip().splitlines()[0] if content else "New Chat")[:60]
            conn.execute(
                """
                INSERT INTO chat_sessions (id, title, model, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, auto_title or "New Chat", model, now_iso, now_iso),
            )
        else:
            conn.execute(
                "UPDATE chat_sessions SET model = ?, updated_at = ? WHERE id = ?",
                (model, now_iso, session_id),
            )
        cur = conn.execute(
            """
            INSERT INTO chat_messages (session_id, role, content, meta, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, role, content, meta, now_iso),
        )
        msg_id = cur.lastrowid
        if max_messages > 0:
            conn.execute(
                """
                DELETE FROM chat_messages
                WHERE session_id = ?
                  AND id NOT IN (
                      SELECT id FROM chat_messages
                      WHERE session_id = ?
                      ORDER BY id DESC
                      LIMIT ?
                  )
                """,
                (session_id, session_id, max_messages),
            )
        if max_sessions > 0:
            conn.execute(
                """
                DELETE FROM chat_sessions
                WHERE id NOT IN (
                    SELECT id FROM chat_sessions ORDER BY updated_at DESC LIMIT ?
                )
                """,
                (max_sessions,),
            )
    return {"id": msg_id, "session_id": session_id, "role": role, "created_at": now_iso}


def delete_chat_session(db_path: Path, session_id: str) -> bool:
    """Delete a persisted chat session and its messages."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM chat_sessions WHERE id = ?", (session_id,))
        return cur.rowcount > 0


def get_finops_insights(
    db_path: Path,
    *,
    hard_cap_usd: float = 15.0,
    days: int = 30,
) -> dict[str, Any]:
    """Compute burn-rate projection, model latency/error reliability, and mode split."""
    init_db(db_path)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).isoformat()
    month_spent = get_month_spend(db_path, hard_cap_usd=hard_cap_usd)

    with get_connection(db_path) as conn:
        daily_rows = conn.execute(
            """
            SELECT substr(timestamp, 1, 10) AS day, COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM requests
            WHERE timestamp >= ?
            GROUP BY day
            """,
            (cutoff,),
        ).fetchall()
        raw_reqs = conn.execute(
            """
            SELECT model, latency_ms, status, fallback_used, prompt_tokens
            FROM requests
            WHERE timestamp >= ?
            """,
            (cutoff,),
        ).fetchall()
        mode_rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(mode, ''), 'ide/direct') AS mode,
                   COUNT(*) AS requests,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd
            FROM requests
            WHERE timestamp >= ?
            GROUP BY COALESCE(NULLIF(mode, ''), 'ide/direct')
            ORDER BY cost_usd DESC
            """,
            (cutoff,),
        ).fetchall()
        session_rows = conn.execute(
            """
            SELECT session_id,
                   COUNT(*) AS requests,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd
            FROM requests
            WHERE timestamp >= ? AND session_id IS NOT NULL AND session_id != ''
            GROUP BY session_id
            ORDER BY cost_usd DESC
            LIMIT 5
            """,
            (cutoff,),
        ).fetchall()
        workspace_rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(repo, ''), 'General Chat / Unscoped') AS workspace,
                   COUNT(*) AS requests,
                   ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd
            FROM requests
            WHERE timestamp >= ?
            GROUP BY COALESCE(NULLIF(repo, ''), 'General Chat / Unscoped')
            ORDER BY cost_usd DESC
            LIMIT 10
            """,
            (cutoff,),
        ).fetchall()

    active_days = len(daily_rows)
    total_window_cost = sum(float(r["cost_usd"]) for r in daily_rows)
    avg_daily = round(total_window_cost / active_days, 6) if active_days > 0 else 0.0
    projected_month = round(avg_daily * 30.0, 4)
    remaining = max(0.0, hard_cap_usd - month_spent)
    days_to_cap = round(remaining / avg_daily, 1) if avg_daily > 0 else None

    by_model_acc: dict[str, dict[str, Any]] = {}
    high_ctx = 0
    for r in raw_reqs:
        if int(r["prompt_tokens"]) > 32000:
            high_ctx += 1
        m = str(r["model"])
        entry = by_model_acc.setdefault(
            m, {"latencies": [], "errors": 0, "fallbacks": 0, "requests": 0}
        )
        entry["requests"] += 1
        entry["latencies"].append(int(r["latency_ms"]))
        if int(r["status"]) >= 400:
            entry["errors"] += 1
        if int(r["fallback_used"]) == 1:
            entry["fallbacks"] += 1

    model_reliability: list[dict[str, Any]] = []
    for model_name, st in by_model_acc.items():
        lats = sorted(st["latencies"])
        n = len(lats)
        p95_idx = min(n - 1, max(0, int(0.95 * (n - 1))))
        model_reliability.append(
            {
                "model": model_name,
                "requests": n,
                "avg_latency_ms": round(sum(lats) / n) if n else 0,
                "p95_latency_ms": lats[p95_idx] if n else 0,
                "error_rate_pct": round((st["errors"] / n) * 100.0, 1) if n else 0.0,
                "fallback_rate_pct": round((st["fallbacks"] / n) * 100.0, 1) if n else 0.0,
            }
        )
    model_reliability.sort(key=lambda item: item["requests"], reverse=True)

    return {
        "window_days": days,
        "burn_rate": {
            "active_days": active_days,
            "avg_daily_usd": avg_daily,
            "projected_month_usd": projected_month,
            "days_to_cap": days_to_cap,
            "high_context_count": high_ctx,
        },
        "model_reliability": model_reliability,
        "by_mode": [dict(r) for r in mode_rows],
        "by_workspace": [dict(r) for r in workspace_rows],
        "top_sessions": [dict(r) for r in session_rows],
    }
