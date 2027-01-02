"""Phase 1C Sprint 2 (1C-02): Core Local Agent Runtime with security boundaries & recovery."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from src import db, worktrees

TaskStatus = Literal[
    "draft",
    "queued",
    "preparing",
    "running",
    "needs_input",
    "awaiting_review",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
    "interrupted",
]

RunStatus = Literal[
    "preparing",
    "running",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
    "interrupted",
]

ApprovalAction = Literal[
    "workspace_write",
    "command_exec",
    "budget_override",
    "checkpoint_rollback",
]

ApprovalStatus = Literal["pending", "approved", "denied", "expired"]

VALID_TASK_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    "draft": {"queued", "cancelled"},
    "queued": {"preparing", "cancelled", "failed"},
    "preparing": {"running", "failed", "cancelled", "interrupted"},
    "running": {
        "needs_input",
        "awaiting_review",
        "completed",
        "failed",
        "cancelled",
        "timed_out",
        "interrupted",
    },
    "needs_input": {"running", "cancelled", "timed_out", "failed", "interrupted"},
    "awaiting_review": {"completed", "running", "failed", "cancelled"},
    "completed": set(),
    "failed": {"queued"},
    "cancelled": set(),
    "timed_out": {"queued"},
    "interrupted": {"queued", "failed", "cancelled"},
}

TERMINAL_TASK_STATUSES: set[TaskStatus] = {"completed", "cancelled"}
ACTIVE_TASK_STATUSES: set[TaskStatus] = {"preparing", "running", "needs_input", "awaiting_review"}

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-or-v1-[A-Za-z0-9_-]{8,}"),
    re.compile(r"cvsthra_(?:dev|gw|usr|adm)_[A-Za-z0-9_-]{6,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{10,}", re.IGNORECASE),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[^\s'\";,]{6,}"),
)

_SENSITIVE_ENV_PREFIXES = (
    "OPENROUTER_",
    "GATEWAY_API_KEY",
    "ORP_GATEWAY",
    "CVSTHRA_",
    "OPENAI_",
    "ANTHROPIC_",
    "GROQ_",
    "TOGETHER_",
    "AWS_",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "DATABASE_URL",
)

_SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SystemRoot",
    "COMSPEC",
)


class RuntimeSecurityError(PermissionError):
    """Raised when an operation violates workspace, approval, or process ownership rules."""


class InvalidStateTransitionError(ValueError):
    """Raised when a task or run transition violates the lifecycle state machine."""


class RuntimePolicy(BaseModel):
    """Explicit execution policy bound to an AgentTask."""

    model_config = ConfigDict(extra="forbid")

    workspace_root: str
    max_runtime_seconds: int = Field(default=600, ge=10, le=3600)
    max_events: int = Field(default=500, ge=20, le=5000)
    allow_network: bool = False
    require_approval_for_writes: bool = True
    local_only: bool = True


class AgentTaskRecord(BaseModel):
    """Persistent AgentTask contract."""

    model_config = ConfigDict(extra="forbid")

    id: str
    workspace_id: str
    execution_target: str
    parent_task_id: str | None = None
    assigned_agent: str
    assigned_model: str
    objective: str
    status: TaskStatus
    idempotency_key: str | None = None
    budget_limit_usd: float
    budget_reserved_usd: float
    budget_actual_usd: float | None = None
    policy: RuntimePolicy
    created_at: str
    updated_at: str


class AgentRunRecord(BaseModel):
    """Persistent AgentRun contract."""

    model_config = ConfigDict(extra="forbid")

    id: str
    task_id: str
    attempt: int
    status: RunStatus
    pid: int | None = None
    process_started_at: float | None = None
    worker_owner: str | None = None
    worktree_path: str | None = None
    branch_name: str | None = None
    checkpoint_ref: str | None = None
    lease_expires_at: float | None = None
    heartbeat_at: float | None = None
    started_at: str
    ended_at: str | None = None
    error_summary: str | None = None


class AgentEventRecord(BaseModel):
    """Bounded immutable AgentEvent contract."""

    model_config = ConfigDict(extra="forbid")

    cursor_id: int
    task_id: str
    run_id: str | None = None
    event_type: str
    payload: dict[str, Any]
    created_at: str


class AgentApprovalRecord(BaseModel):
    """Explicit human/coordinator approval gate."""

    model_config = ConfigDict(extra="forbid")

    id: str
    task_id: str
    run_id: str | None = None
    action_type: ApprovalAction
    action_summary: str
    status: ApprovalStatus
    requested_by: str
    decided_by: str | None = None
    decision_note: str | None = None
    created_at: str
    decided_at: str | None = None


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_secrets(text: str) -> str:
    """Redact tokens, API keys, and bearer headers from logs/events/errors."""
    cleaned = text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def _redact_payload(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_secrets(obj)
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if any(marker in lk for marker in ("secret", "token", "password", "api_key")):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = _redact_payload(v)
        return sanitized
    if isinstance(obj, list):
        return [_redact_payload(item) for item in obj]
    return obj


def validate_workspace_path(workspace_root: Path, candidate_path: str | Path) -> Path:
    """Resolve candidate_path and enforce containment within workspace_root (blocks symlinks)."""
    root_real = workspace_root.resolve(strict=True)
    if not root_real.is_dir():
        raise RuntimeSecurityError(f"Workspace root is not a directory: {workspace_root}")

    raw = Path(candidate_path)
    if ".." in raw.parts:
        raise RuntimeSecurityError("Path traversal ('..') is forbidden.")

    joined = raw if raw.is_absolute() else (root_real / raw)
    # Check symlink components along the path before full resolve
    probe = joined
    while True:
        if probe.is_symlink():
            target = probe.resolve(strict=False)
            try:
                target.relative_to(root_real)
            except ValueError as exc:
                raise RuntimeSecurityError(
                    f"Symlink target escapes approved workspace root: {probe}"
                ) from exc
        if probe == root_real or probe == probe.parent:
            break
        probe = probe.parent

    resolved = joined.resolve(strict=False)
    try:
        resolved.relative_to(root_real)
    except ValueError as exc:
        raise RuntimeSecurityError(
            f"Path escapes approved workspace root: {candidate_path}"
        ) from exc
    return resolved


def build_sanitized_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip credentials/secrets so agent subprocesses never inherit Gateway/provider keys."""
    source = base_env if base_env is not None else dict(os.environ)
    env: dict[str, str] = {}
    for k in _SAFE_ENV_KEYS:
        if k in source:
            env[k] = source[k]
    for k, v in source.items():
        if k in env:
            continue
        if any(k.upper().startswith(pref) for pref in _SENSITIVE_ENV_PREFIXES):
            continue
        if any(marker in k.upper() for marker in ("SECRET", "TOKEN", "PASSWORD", "KEY")):
            continue
        env[k] = v
    return env


def _row_to_task(row: Any) -> AgentTaskRecord:
    return AgentTaskRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        execution_target=str(row["execution_target"]),
        parent_task_id=row["parent_task_id"],
        assigned_agent=str(row["assigned_agent"]),
        assigned_model=str(row["assigned_model"]),
        objective=str(row["objective"]),
        status=row["status"],
        idempotency_key=row["idempotency_key"],
        budget_limit_usd=float(row["budget_limit_usd"]),
        budget_reserved_usd=float(row["budget_reserved_usd"]),
        budget_actual_usd=(
            float(row["budget_actual_usd"]) if row["budget_actual_usd"] is not None else None
        ),
        policy=RuntimePolicy.model_validate_json(str(row["policy_json"])),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_run(row: Any) -> AgentRunRecord:
    return AgentRunRecord(
        id=str(row["id"]),
        task_id=str(row["task_id"]),
        attempt=int(row["attempt"]),
        status=row["status"],
        pid=int(row["pid"]) if row["pid"] is not None else None,
        process_started_at=(
            float(row["process_started_at"]) if row["process_started_at"] is not None else None
        ),
        worker_owner=row["worker_owner"],
        worktree_path=row["worktree_path"],
        branch_name=row["branch_name"],
        checkpoint_ref=row["checkpoint_ref"],
        lease_expires_at=(
            float(row["lease_expires_at"]) if row["lease_expires_at"] is not None else None
        ),
        heartbeat_at=float(row["heartbeat_at"]) if row["heartbeat_at"] is not None else None,
        started_at=str(row["started_at"]),
        ended_at=row["ended_at"],
        error_summary=row["error_summary"],
    )


def _row_to_approval(row: Any) -> AgentApprovalRecord:
    return AgentApprovalRecord(
        id=str(row["id"]),
        task_id=str(row["task_id"]),
        run_id=row["run_id"],
        action_type=row["action_type"],
        action_summary=str(row["action_summary"]),
        status=row["status"],
        requested_by=str(row["requested_by"]),
        decided_by=row["decided_by"],
        decision_note=row["decision_note"],
        created_at=str(row["created_at"]),
        decided_at=row["decided_at"],
    )


def _append_event_in_tx(
    conn: Any,
    *,
    task_id: str,
    run_id: str | None,
    event_type: str,
    payload: dict[str, Any],
    max_events: int = 500,
) -> AgentEventRecord:
    now_iso = _utc_iso()
    clean_payload = _redact_payload(payload)
    payload_str = json.dumps(clean_payload)
    cur = conn.execute(
        """
        INSERT INTO agent_events (task_id, run_id, event_type, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (task_id, run_id, event_type, payload_str, now_iso),
    )
    cursor_id = int(cur.lastrowid)
    # Enforce bounded event storage per task
    conn.execute(
        """
        DELETE FROM agent_events
        WHERE task_id = ?
          AND cursor_id NOT IN (
              SELECT cursor_id FROM agent_events
              WHERE task_id = ?
              ORDER BY cursor_id DESC
              LIMIT ?
          )
        """,
        (task_id, task_id, max_events),
    )
    return AgentEventRecord(
        cursor_id=cursor_id,
        task_id=task_id,
        run_id=run_id,
        event_type=event_type,
        payload=clean_payload,
        created_at=now_iso,
    )


def enforce_council_policy_for_task(
    db_path: Path,
    *,
    agent_id: str,
    model: str,
    provider: str | None = None,
    action: str | None = None,
    budget_limit_usd: float = 0.0,
    max_runtime_seconds: int = 600,
) -> None:
    """Enforce active Council constitution and permission profile (fail-closed)."""
    from src import council_constitution, council_permissions

    constitution = council_constitution.load_constitution(db_path)
    if constitution is None:
        return
    if not council_constitution.verify_constitution_integrity(db_path, constitution.version):
        raise RuntimeSecurityError(
            f"Council constitution v{constitution.version} failed integrity verification."
        )
    profile = council_permissions.load_permission_profile(db_path, agent_id)
    if profile is None:
        raise RuntimeSecurityError(
            f"Agent {agent_id!r} denied: no Council permission profile registered."
        )
    eff = council_permissions.effective_permissions(db_path, agent_id)
    if not council_permissions.is_model_allowed(eff, model):
        raise RuntimeSecurityError(
            f"Model {model!r} denied for agent {agent_id!r} by Council policy."
        )
    if provider is not None and not council_permissions.is_provider_allowed(eff, provider):
        raise RuntimeSecurityError(
            f"Provider {provider!r} denied for agent {agent_id!r} by Council policy."
        )
    if action is not None and not council_permissions.is_action_allowed(eff, action):
        raise RuntimeSecurityError(
            f"Action {action!r} denied for agent {agent_id!r} by Council policy."
        )
    if eff.max_budget_usd is not None and float(budget_limit_usd) > float(eff.max_budget_usd):
        raise RuntimeSecurityError(
            f"Budget {budget_limit_usd} exceeds Council limit "
            f"{eff.max_budget_usd} for {agent_id!r}."
        )
    if eff.max_runtime_seconds is not None and int(max_runtime_seconds) > int(
        eff.max_runtime_seconds
    ):
        raise RuntimeSecurityError(
            f"Runtime {max_runtime_seconds}s exceeds Council limit "
            f"{eff.max_runtime_seconds}s for {agent_id!r}."
        )


def _ensure_run_lease_fresh_in_tx(
    conn: Any,
    run_id: str,
    *,
    worker_owner: str,
    now: float | None = None,
) -> AgentRunRecord:
    """Atomically verify run lease, worker ownership, and absence of interrupts."""
    eff_now = now if now is not None else time.time()
    r_row = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
    if r_row is None:
        raise KeyError(f"Unknown run_id: {run_id}")
    run = _row_to_run(r_row)
    if run.status not in ("preparing", "running"):
        raise RuntimeSecurityError(f"Run {run_id} is not active (status={run.status!r}).")
    if run.worker_owner != worker_owner:
        raise RuntimeSecurityError(
            f"Stale worker {worker_owner!r} fenced from run {run_id} (owner={run.worker_owner!r})."
        )
    if run.lease_expires_at is None or run.lease_expires_at <= eff_now:
        raise RuntimeSecurityError(f"Lease expired for run {run_id}.")
    t_row = conn.execute("SELECT status FROM agent_tasks WHERE id = ?", (run.task_id,)).fetchone()
    if t_row is None or str(t_row["status"]) in ("cancelled", "interrupted"):
        raise RuntimeSecurityError(
            f"Run {run_id} fenced: task {run.task_id} is {t_row['status'] if t_row else 'missing'}."
        )
    has_int = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='interrupt_records'"
    ).fetchone()
    if has_int is not None:
        int_row = conn.execute(
            "SELECT 1 FROM interrupt_records "
            "WHERE task_id = ? AND status IN ('requested', 'confirmed') LIMIT 1",
            (run.task_id,),
        ).fetchone()
        if int_row is not None:
            raise RuntimeSecurityError(
                f"Run {run_id} fenced: active interrupt on task {run.task_id}."
            )
    return run


def heartbeat_run(
    db_path: Path,
    run_id: str,
    *,
    worker_owner: str,
    extend_seconds: float = 120.0,
    now: float | None = None,
) -> AgentRunRecord:
    """Extend an active worker lease atomically after verifying ownership and freshness."""
    db.init_db(db_path)
    eff_now = now if now is not None else time.time()
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _ensure_run_lease_fresh_in_tx(conn, run_id, worker_owner=worker_owner, now=eff_now)
            conn.execute(
                "UPDATE agent_runs SET heartbeat_at = ?, lease_expires_at = ? WHERE id = ?",
                (eff_now, eff_now + extend_seconds, run_id),
            )
            updated = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            conn.commit()
            return _row_to_run(updated)
        except Exception:
            conn.rollback()
            raise


def complete_run(
    db_path: Path,
    run_id: str,
    *,
    worker_owner: str,
    status: Literal["completed", "failed"] = "completed",
    error_summary: str | None = None,
    now: float | None = None,
) -> AgentRunRecord:
    """Atomically finalize a run and its parent task only if the worker lease is fresh."""
    db.init_db(db_path)
    eff_now = now if now is not None else time.time()
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            run = _ensure_run_lease_fresh_in_tx(
                conn, run_id, worker_owner=worker_owner, now=eff_now
            )
            now_iso = _utc_iso()
            clean_err = redact_secrets(error_summary) if error_summary else None
            conn.execute(
                "UPDATE agent_runs SET status = ?, ended_at = ?, error_summary = ? WHERE id = ?",
                (status, now_iso, clean_err, run_id),
            )
            conn.execute(
                "UPDATE agent_tasks SET status = ?, updated_at = ? WHERE id = ?",
                (status, now_iso, run.task_id),
            )
            _append_event_in_tx(
                conn,
                task_id=run.task_id,
                run_id=run_id,
                event_type=f"run_{status}",
                payload={"worker_owner": worker_owner},
            )
            updated = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            conn.commit()
            return _row_to_run(updated)
        except Exception:
            conn.rollback()
            raise


def create_task(
    db_path: Path,
    *,
    workspace_id: str,
    objective: str,
    policy: RuntimePolicy,
    assigned_agent: str = "local-agent",
    assigned_model: str = "openrouter/free",
    execution_target: str = "local_worktree",
    parent_task_id: str | None = None,
    idempotency_key: str | None = None,
    budget_limit_usd: float = 0.0,
    initial_status: TaskStatus = "queued",
) -> AgentTaskRecord:
    """Create an AgentTask idempotently after validating workspace root and policy."""
    db.init_db(db_path)
    enforce_council_policy_for_task(
        db_path,
        agent_id=assigned_agent,
        model=assigned_model,
        budget_limit_usd=budget_limit_usd,
        max_runtime_seconds=policy.max_runtime_seconds,
    )
    root_path = Path(policy.workspace_root)
    validate_workspace_path(root_path, ".")
    if initial_status not in ("draft", "queued"):
        raise InvalidStateTransitionError(f"Invalid initial task status: {initial_status}")

    clean_objective = redact_secrets(objective.strip())
    if not clean_objective:
        raise ValueError("Task objective must not be empty.")

    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if idempotency_key:
                existing = conn.execute(
                    "SELECT * FROM agent_tasks WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    conn.commit()
                    return _row_to_task(existing)

            task_id = f"task-{uuid.uuid4().hex[:12]}"
            now_iso = _utc_iso()
            conn.execute(
                """
                INSERT INTO agent_tasks (
                    id, workspace_id, execution_target, parent_task_id,
                    assigned_agent, assigned_model, objective, status,
                    idempotency_key, budget_limit_usd, budget_reserved_usd,
                    budget_actual_usd, policy_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, NULL, ?, ?, ?)
                """,
                (
                    task_id,
                    workspace_id,
                    execution_target,
                    parent_task_id,
                    assigned_agent,
                    assigned_model,
                    clean_objective,
                    initial_status,
                    idempotency_key,
                    max(0.0, float(budget_limit_usd)),
                    policy.model_dump_json(),
                    now_iso,
                    now_iso,
                ),
            )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=None,
                event_type="task_created",
                payload={"status": initial_status, "assigned_model": assigned_model},
                max_events=policy.max_events,
            )
            row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            conn.commit()
            return _row_to_task(row)
        except Exception:
            conn.rollback()
            raise


def get_task(db_path: Path, task_id: str) -> AgentTaskRecord | None:
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(row) if row is not None else None


def list_tasks(
    db_path: Path, *, status: TaskStatus | None = None, limit: int = 50
) -> list[AgentTaskRecord]:
    db.init_db(db_path)
    capped = max(1, min(limit, 200))
    with db.get_connection(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM agent_tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, capped),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM agent_tasks ORDER BY created_at DESC LIMIT ?",
                (capped,),
            ).fetchall()
    return [_row_to_task(r) for r in rows]


def transition_task(
    db_path: Path,
    task_id: str,
    new_status: TaskStatus,
    *,
    reason: str | None = None,
) -> AgentTaskRecord:
    """Enforce deterministic task lifecycle transitions atomically."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown task_id: {task_id}")
            task = _row_to_task(row)
            allowed = VALID_TASK_TRANSITIONS[task.status]
            if new_status not in allowed:
                raise InvalidStateTransitionError(
                    f"Cannot transition task {task_id} from {task.status!r} to {new_status!r}"
                )
            now_iso = _utc_iso()
            conn.execute(
                "UPDATE agent_tasks SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, now_iso, task_id),
            )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=None,
                event_type="task_transitioned",
                payload={
                    "from": task.status,
                    "to": new_status,
                    "reason": redact_secrets(reason) if reason else None,
                },
                max_events=task.policy.max_events,
            )
            updated = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            conn.commit()
            return _row_to_task(updated)
        except Exception:
            conn.rollback()
            raise


def claim_task_run(
    db_path: Path,
    task_id: str,
    *,
    worker_owner: str,
    lease_seconds: float = 120.0,
    now: float | None = None,
) -> AgentRunRecord:
    """Atomically claim a queued task and create a fenced AgentRun (prevents double-claim)."""
    db.init_db(db_path)
    eff_now = now if now is not None else time.time()
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown task_id: {task_id}")
            task = _row_to_task(row)
            if task.status != "queued":
                raise InvalidStateTransitionError(
                    f"Task {task_id} must be 'queued' to claim run (got {task.status!r})"
                )
            has_int = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='interrupt_records'"
            ).fetchone()
            if has_int is not None:
                int_row = conn.execute(
                    "SELECT 1 FROM interrupt_records "
                    "WHERE task_id = ? AND status IN ('requested', 'confirmed') LIMIT 1",
                    (task_id,),
                ).fetchone()
                if int_row is not None:
                    raise RuntimeSecurityError(
                        f"Task {task_id} cannot be claimed: active Council interrupt."
                    )
            enforce_council_policy_for_task(
                db_path,
                agent_id=task.assigned_agent,
                model=task.assigned_model,
                budget_limit_usd=task.budget_limit_usd,
                max_runtime_seconds=task.policy.max_runtime_seconds,
            )

            max_attempt_row = conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS m FROM agent_runs WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            next_attempt = int(max_attempt_row["m"]) + 1
            run_id = f"run-{uuid.uuid4().hex[:12]}"
            now_iso = _utc_iso()

            conn.execute(
                "UPDATE agent_tasks SET status = 'preparing', updated_at = ? WHERE id = ?",
                (now_iso, task_id),
            )
            conn.execute(
                """
                INSERT INTO agent_runs (
                    id, task_id, attempt, status, worker_owner,
                    lease_expires_at, heartbeat_at, started_at
                )
                VALUES (?, ?, ?, 'preparing', ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    next_attempt,
                    worker_owner,
                    eff_now + lease_seconds,
                    eff_now,
                    now_iso,
                ),
            )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=run_id,
                event_type="run_claimed",
                payload={"attempt": next_attempt, "worker_owner": worker_owner},
                max_events=task.policy.max_events,
            )
            run_row = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            conn.commit()
            return _row_to_run(run_row)
        except Exception:
            conn.rollback()
            raise


def create_pre_edit_checkpoint(
    repo_root: Path,
    *,
    runner: worktrees.Runner = worktrees._default_runner,
) -> str:
    """Create a non-destructive Git checkpoint ref (git stash create or HEAD SHA)."""
    stash_res = runner(["git", "stash", "create", "cvsthra-pre-edit-checkpoint"], repo_root)
    if stash_res.returncode == 0 and stash_res.stdout.strip():
        return stash_res.stdout.strip()
    head_res = runner(["git", "rev-parse", "HEAD"], repo_root)
    if head_res.returncode != 0 or not head_res.stdout.strip():
        raise RuntimeError(head_res.stderr.strip() or "Failed to resolve Git HEAD for checkpoint")
    return head_res.stdout.strip()


def prepare_run_workspace(
    db_path: Path,
    run_id: str,
    *,
    runner: worktrees.Runner = worktrees._default_runner,
) -> AgentRunRecord:
    """Attach isolated worktree + pre-edit checkpoint to a preparing run and start it."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        run_row = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
        if run_row is None:
            raise KeyError(f"Unknown run_id: {run_id}")
        run = _row_to_run(run_row)
        if run.status != "preparing":
            raise InvalidStateTransitionError(f"Run {run_id} is {run.status!r}, expected preparing")
        task_row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (run.task_id,)).fetchone()
        task = _row_to_task(task_row)

    repo_root = Path(task.policy.workspace_root).resolve(strict=True)
    checkpoint_ref = create_pre_edit_checkpoint(repo_root, runner=runner)
    wt_slug = f"{run.task_id}-a{run.attempt}"[:48]
    wt_info = worktrees.create_worktree(wt_slug, repo_root=repo_root, runner=runner)

    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            now_iso = _utc_iso()
            conn.execute(
                """
                UPDATE agent_runs
                SET status = 'running', worktree_path = ?, branch_name = ?, checkpoint_ref = ?
                WHERE id = ? AND status = 'preparing'
                """,
                (wt_info["path"], wt_info["branch"], checkpoint_ref, run_id),
            )
            conn.execute(
                "UPDATE agent_tasks SET status = 'running', updated_at = ? WHERE id = ?",
                (now_iso, task.id),
            )
            _append_event_in_tx(
                conn,
                task_id=task.id,
                run_id=run_id,
                event_type="workspace_prepared",
                payload={
                    "worktree_path": wt_info["path"],
                    "branch": wt_info["branch"],
                    "checkpoint_ref": checkpoint_ref,
                },
                max_events=task.policy.max_events,
            )
            updated = conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            conn.commit()
            return _row_to_run(updated)
        except Exception:
            conn.rollback()
            raise


def request_approval(
    db_path: Path,
    *,
    task_id: str,
    run_id: str | None,
    action_type: ApprovalAction,
    action_summary: str,
    requested_by: str,
) -> AgentApprovalRecord:
    """Create a pending AgentApproval gate before privileged/destructive operations."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            t_row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            if t_row is None:
                raise KeyError(f"Unknown task_id: {task_id}")
            task = _row_to_task(t_row)
            app_id = f"apr-{uuid.uuid4().hex[:12]}"
            now_iso = _utc_iso()
            clean_summary = redact_secrets(action_summary)
            conn.execute(
                """
                INSERT INTO agent_approvals (
                    id, task_id, run_id, action_type, action_summary,
                    status, requested_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (app_id, task_id, run_id, action_type, clean_summary, requested_by, now_iso),
            )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=run_id,
                event_type="approval_requested",
                payload={"approval_id": app_id, "action_type": action_type},
                max_events=task.policy.max_events,
            )
            row = conn.execute("SELECT * FROM agent_approvals WHERE id = ?", (app_id,)).fetchone()
            conn.commit()
            return _row_to_approval(row)
        except Exception:
            conn.rollback()
            raise


def decide_approval(
    db_path: Path,
    approval_id: str,
    *,
    decision: Literal["approved", "denied"],
    decided_by: str,
    note: str | None = None,
) -> AgentApprovalRecord:
    """Approve or deny a pending AgentApproval exactly once."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT * FROM agent_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown approval_id: {approval_id}")
            apr = _row_to_approval(row)
            if apr.status != "pending":
                raise InvalidStateTransitionError(
                    f"Approval {approval_id} already decided ({apr.status!r})"
                )
            now_iso = _utc_iso()
            clean_note = redact_secrets(note) if note else None
            conn.execute(
                """
                UPDATE agent_approvals
                SET status = ?, decided_by = ?, decision_note = ?, decided_at = ?
                WHERE id = ?
                """,
                (decision, decided_by, clean_note, now_iso, approval_id),
            )
            _append_event_in_tx(
                conn,
                task_id=apr.task_id,
                run_id=apr.run_id,
                event_type="approval_decided",
                payload={
                    "approval_id": approval_id,
                    "decision": decision,
                    "decided_by": decided_by,
                },
            )
            updated = conn.execute(
                "SELECT * FROM agent_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            conn.commit()
            return _row_to_approval(updated)
        except Exception:
            conn.rollback()
            raise


def require_approved_action(db_path: Path, task_id: str, action_type: ApprovalAction) -> None:
    """Fail-closed check that an approved AgentApproval exists for task_id + action_type."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM agent_approvals
            WHERE task_id = ? AND action_type = ? AND status = 'approved'
            LIMIT 1
            """,
            (task_id, action_type),
        ).fetchone()
    if row is None:
        raise RuntimeSecurityError(
            f"Operation {action_type!r} on task {task_id} denied: missing explicit approval."
        )


def consume_approved_action(
    db_path: Path,
    *,
    task_id: str,
    action_type: ApprovalAction,
    action_summary: str | None = None,
    run_id: str | None = None,
    worker_owner: str | None = None,
    now: float | None = None,
) -> AgentApprovalRecord:
    """Atomically verify lease (if provided) and consume a one-time AgentApproval."""
    db.init_db(db_path)
    eff_now = now if now is not None else time.time()
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if run_id is not None:
                if not worker_owner:
                    raise RuntimeSecurityError("worker_owner required when run_id is specified.")
                _ensure_run_lease_fresh_in_tx(conn, run_id, worker_owner=worker_owner, now=eff_now)
            if action_summary is not None:
                row = conn.execute(
                    """
                    SELECT * FROM agent_approvals
                    WHERE task_id = ? AND action_type = ? AND action_summary = ?
                      AND status = 'approved'
                    ORDER BY created_at ASC LIMIT 1
                    """,
                    (task_id, action_type, redact_secrets(action_summary)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM agent_approvals
                    WHERE task_id = ? AND action_type = ? AND status = 'approved'
                    ORDER BY created_at ASC LIMIT 1
                    """,
                    (task_id, action_type),
                ).fetchone()
            if row is None:
                raise RuntimeSecurityError(
                    f"Operation {action_type!r} on task {task_id} denied: "
                    "missing or already consumed approval."
                )
            app_id = str(row["id"])
            cur = conn.execute(
                "UPDATE agent_approvals SET status = 'expired' "
                "WHERE id = ? AND status = 'approved'",
                (app_id,),
            )
            if cur.rowcount != 1:
                raise RuntimeSecurityError(
                    f"Approval {app_id} could not be consumed atomically (replay blocked)."
                )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=run_id,
                event_type="approval_consumed",
                payload={"approval_id": app_id, "action_type": action_type},
            )
            updated = conn.execute(
                "SELECT * FROM agent_approvals WHERE id = ?", (app_id,)
            ).fetchone()
            conn.commit()
            return _row_to_approval(updated)
        except Exception:
            conn.rollback()
            raise


def _default_pid_matches(pid: int, expected_started_at: float | None) -> bool:
    """Verify PID exists and (when ps is available) has not been reused by a newer process."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if expected_started_at is None:
        return True
    # Best-effort lstart check on POSIX to prevent killing an unrelated recycled PID
    if os.name == "posix":
        res = subprocess.run(
            ["ps", "-p", str(pid), "-o", "etimes="],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            elapsed_s = int(res.stdout.strip())
            approx_started = time.time() - elapsed_s
            # If the live OS process started >30s after our recorded process_started_at, PID reused
            if approx_started - expected_started_at > 30.0:
                return False
    return True


def cancel_task_and_runs(
    db_path: Path,
    task_id: str,
    *,
    reason: str = "cancelled_by_user",
    pid_verifier: Callable[[int, float | None], bool] = _default_pid_matches,
    killer: Callable[[int, int], None] = os.kill,
) -> AgentTaskRecord:
    """Cancel task & active runs safely, signaling only verified owned PIDs."""
    db.init_db(db_path)
    pids_to_signal: list[tuple[int, float | None]] = []
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            t_row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            if t_row is None:
                raise KeyError(f"Unknown task_id: {task_id}")
            task = _row_to_task(t_row)
            if task.status in TERMINAL_TASK_STATUSES:
                conn.commit()
                return task

            now_iso = _utc_iso()
            active_runs = conn.execute(
                "SELECT * FROM agent_runs WHERE task_id = ? AND status IN ('preparing', 'running')",
                (task_id,),
            ).fetchall()
            for r in active_runs:
                if r["pid"] is not None:
                    pids_to_signal.append((int(r["pid"]), r["process_started_at"]))
            conn.execute(
                """
                UPDATE agent_runs
                SET status = 'cancelled', ended_at = ?, error_summary = ?
                WHERE task_id = ? AND status IN ('preparing', 'running')
                """,
                (now_iso, redact_secrets(reason), task_id),
            )
            conn.execute(
                "UPDATE agent_tasks SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now_iso, task_id),
            )
            _append_event_in_tx(
                conn,
                task_id=task_id,
                run_id=None,
                event_type="task_cancelled",
                payload={"reason": redact_secrets(reason)},
                max_events=task.policy.max_events,
            )
            updated = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    for pid, started_at in pids_to_signal:
        if pid_verifier(pid, started_at):
            try:
                killer(pid, signal.SIGTERM)
            except OSError:
                pass
    return _row_to_task(updated)


def recover_orphaned_runs(
    db_path: Path,
    *,
    now: float | None = None,
    pid_verifier: Callable[[int, float | None], bool] = _default_pid_matches,
) -> list[str]:
    """Mark stranded preparing/running runs (expired lease or dead/reused PID) as interrupted."""
    db.init_db(db_path)
    eff_now = now if now is not None else time.time()
    recovered_tasks: list[str] = []
    with db.get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT * FROM agent_runs WHERE status IN ('preparing', 'running')"
            ).fetchall()
            now_iso = _utc_iso()
            for r in rows:
                run = _row_to_run(r)
                lease_expired = run.lease_expires_at is None or run.lease_expires_at <= eff_now
                pid_dead_or_reused = run.pid is not None and not pid_verifier(
                    run.pid, run.process_started_at
                )
                if not (lease_expired or pid_dead_or_reused):
                    continue
                reason = "pid_dead_or_reused" if pid_dead_or_reused else "lease_expired_on_boot"
                conn.execute(
                    """
                    UPDATE agent_runs
                    SET status = 'interrupted', ended_at = ?, error_summary = ?
                    WHERE id = ? AND status IN ('preparing', 'running')
                    """,
                    (now_iso, reason, run.id),
                )
                conn.execute(
                    """
                    UPDATE agent_tasks SET status = 'interrupted', updated_at = ?
                    WHERE id = ? AND status IN ('preparing', 'running')
                    """,
                    (now_iso, run.task_id),
                )
                _append_event_in_tx(
                    conn,
                    task_id=run.task_id,
                    run_id=run.id,
                    event_type="orphan_run_recovered",
                    payload={"run_id": run.id, "reason": reason},
                )
                recovered_tasks.append(run.task_id)
            conn.commit()
            return recovered_tasks
        except Exception:
            conn.rollback()
            raise


def list_task_events(
    db_path: Path,
    task_id: str,
    *,
    after_cursor: int = 0,
    limit: int = 100,
) -> list[AgentEventRecord]:
    """Return AgentEvent records after cursor_id for SSE/HTTP replay."""
    db.init_db(db_path)
    capped = max(1, min(limit, 500))
    with db.get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT cursor_id, task_id, run_id, event_type, payload_json, created_at
            FROM agent_events
            WHERE task_id = ? AND cursor_id > ?
            ORDER BY cursor_id ASC
            LIMIT ?
            """,
            (task_id, after_cursor, capped),
        ).fetchall()
    return [
        AgentEventRecord(
            cursor_id=int(r["cursor_id"]),
            task_id=str(r["task_id"]),
            run_id=r["run_id"],
            event_type=str(r["event_type"]),
            payload=json.loads(str(r["payload_json"])),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]
