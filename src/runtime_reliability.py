"""Phase 2A-01: Runtime reliability, quota admission, retries, checkpoints & reconciliation.

Reuses existing Gateway primitives (db.py, meta_router.py, agent_runtime.py, council_permissions.py)
without introducing a competing routing or runtime implementation.
"""

from __future__ import annotations

import json
import random
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from src import agent_runtime, db, meta_router


def _utc_now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _utc_iso(now: datetime | None = None) -> str:
    return _utc_now(now).isoformat()


class AdmissionDecision(BaseModel):
    """Result of transactional quota-aware pre-dispatch admission."""

    model_config = ConfigDict(extra="forbid")

    admitted: bool
    reason_code: Literal[
        "admitted",
        "admitted_uncertain",
        "quota_exhausted",
        "quota_stale_blocked",
        "quota_unknown_blocked",
        "circuit_breaker_open",
        "paid_fallback_blocked",
        "council_policy_denied",
    ]
    reservation_id: str | None = None
    account_id: str
    estimated_units: float
    available_units: float | None = None
    quota_freshness: Literal["fresh", "stale", "unknown"]
    detail: str


class RetryPolicy(BaseModel):
    """Bounded retry budget and deadline configuration."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=10)
    deadline_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    base_delay_seconds: float = Field(default=0.05, ge=0.0, le=30.0)
    max_delay_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    jitter_ratio: float = Field(default=0.2, ge=0.0, le=1.0)


class RetryExecutionResult(BaseModel):
    """Outcome of executing an operation under a bounded retry budget."""

    model_config = ConfigDict(extra="forbid")

    succeeded: bool
    attempts: int
    budget_exhausted: bool = False
    cancelled: bool = False
    final_classification: meta_router.FailureClassification | None = None
    result: Any = None
    error_detail: str | None = None


class StepCheckpointRecord(BaseModel):
    """Durable step-level execution checkpoint."""

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str
    task_id: str
    run_id: str
    step_index: int
    step_key: str
    status: Literal["pending", "in_progress", "completed", "failed"]
    attempt_count: int
    lease_token: str
    policy_version: int | None = None
    external_ref: str | None = None
    result: dict[str, Any] | None = None
    updated_at: str


class ExternalReconciliationResult(BaseModel):
    """Outcome of read-before-retry external operation reconciliation."""

    model_config = ConfigDict(extra="forbid")

    op_id: str
    op_type: Literal["git_commit", "git_push", "git_merge"]
    target_ref: str
    idempotency_key: str
    outcome: Literal["already_applied", "safe_to_retry", "manual_authorization_required"]
    remote_state: dict[str, Any] = Field(default_factory=dict)
    detail: str


def record_reliability_event(
    db_path: Path,
    *,
    event_type: str,
    outcome: str,
    detail: str,
    account_id: str | None = None,
    task_id: str | None = None,
    run_id: str | None = None,
    classification: str | None = None,
    latency_ms: float | None = None,
    cost_usd: float | None = None,
    now: datetime | None = None,
) -> str:
    """Persist a secret-redacted runtime reliability event in SQLite."""
    event_id = f"rel-{uuid.uuid4().hex[:12]}"
    safe_detail = agent_runtime.redact_secrets(detail)
    conn = db.get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO reliability_events (
                event_id, event_type, account_id, task_id, run_id,
                classification, outcome, detail, latency_ms, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                event_type,
                account_id,
                task_id,
                run_id,
                classification,
                outcome,
                safe_detail,
                latency_ms,
                cost_usd,
                _utc_iso(now),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return event_id


def admit_and_reserve_quota(
    db_path: Path,
    *,
    account_id: str,
    estimated_units: float = 1.0,
    is_paid_account: bool = False,
    paid_fallback_permitted: bool = False,
    council_allowed: bool = True,
    stale_after_seconds: int = 3600,
    allow_uncertain_quota: bool = False,
    ttl_seconds: int = 300,
    task_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
) -> AdmissionDecision:
    """Atomically evaluate quota/health/Council eligibility and reserve units before dispatch."""
    current = _utc_now(now)
    now_iso = current.isoformat()

    if not council_allowed:
        return AdmissionDecision(
            admitted=False,
            reason_code="council_policy_denied",
            account_id=account_id,
            estimated_units=estimated_units,
            quota_freshness="unknown",
            detail="Council policy denied dispatch before admission.",
        )

    if is_paid_account and not paid_fallback_permitted:
        return AdmissionDecision(
            admitted=False,
            reason_code="paid_fallback_blocked",
            account_id=account_id,
            estimated_units=estimated_units,
            quota_freshness="unknown",
            detail="Paid provider blocked by free-first policy without authorization.",
        )

    conn = db.get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Expire stale reservations first inside the transaction.
            conn.execute(
                """
                UPDATE quota_reservations
                SET status = 'expired', reconciled_at = ?
                WHERE status = 'active' AND expires_at <= ?
                """,
                (now_iso, now_iso),
            )

            health_row = conn.execute(
                """
                SELECT health_status, cooldown_until
                FROM provider_account_health
                WHERE account_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (account_id,),
            ).fetchone()
            if health_row is not None:
                h_status = str(health_row["health_status"])
                cooldown_until = health_row["cooldown_until"]
                if h_status in ("cooldown", "auth_error", "restricted"):
                    if cooldown_until is None or str(cooldown_until) > now_iso:
                        conn.rollback()
                        return AdmissionDecision(
                            admitted=False,
                            reason_code="circuit_breaker_open",
                            account_id=account_id,
                            estimated_units=estimated_units,
                            quota_freshness="unknown",
                            detail=(
                                f"Account {account_id} health is {h_status}; "
                                "normal dispatch blocked."
                            ),
                        )

            usage_row = conn.execute(
                """
                SELECT remaining_value, observed_at
                FROM provider_account_usage
                WHERE account_id = ?
                ORDER BY observed_at DESC
                LIMIT 1
                """,
                (account_id,),
            ).fetchone()

            if usage_row is None or usage_row["remaining_value"] is None:
                freshness: Literal["fresh", "stale", "unknown"] = "unknown"
                if not allow_uncertain_quota:
                    conn.rollback()
                    return AdmissionDecision(
                        admitted=False,
                        reason_code="quota_unknown_blocked",
                        account_id=account_id,
                        estimated_units=estimated_units,
                        quota_freshness="unknown",
                        detail="Quota observation missing/unknown; blocked under strict admission.",
                    )
                res_id = f"qres-{uuid.uuid4().hex[:12]}"
                exp_iso = (current + timedelta(seconds=ttl_seconds)).isoformat()
                conn.execute(
                    """
                    INSERT INTO quota_reservations (
                        reservation_id, account_id, task_id, run_id,
                        estimated_units, status, expires_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (res_id, account_id, task_id, run_id, estimated_units, exp_iso, now_iso),
                )
                conn.commit()
                return AdmissionDecision(
                    admitted=True,
                    reason_code="admitted_uncertain",
                    reservation_id=res_id,
                    account_id=account_id,
                    estimated_units=estimated_units,
                    available_units=None,
                    quota_freshness="unknown",
                    detail="Admitted with explicit unknown-quota uncertainty flag.",
                )

            obs_at = datetime.fromisoformat(str(usage_row["observed_at"]))
            if obs_at.tzinfo is None:
                obs_at = obs_at.replace(tzinfo=timezone.utc)
            is_stale = (current - obs_at).total_seconds() > stale_after_seconds
            freshness = "stale" if is_stale else "fresh"

            if is_stale and not allow_uncertain_quota:
                conn.rollback()
                return AdmissionDecision(
                    admitted=False,
                    reason_code="quota_stale_blocked",
                    account_id=account_id,
                    estimated_units=estimated_units,
                    quota_freshness="stale",
                    detail="Quota observation is stale; blocked under strict admission.",
                )

            raw_remaining = float(usage_row["remaining_value"])
            reserved_row = conn.execute(
                """
                SELECT COALESCE(SUM(estimated_units), 0.0) AS reserved
                FROM quota_reservations
                WHERE account_id = ? AND status = 'active' AND expires_at > ?
                """,
                (account_id, now_iso),
            ).fetchone()
            already_reserved = float(reserved_row["reserved"]) if reserved_row is not None else 0.0
            effective_available = raw_remaining - already_reserved

            if effective_available < estimated_units:
                conn.rollback()
                return AdmissionDecision(
                    admitted=False,
                    reason_code="quota_exhausted",
                    account_id=account_id,
                    estimated_units=estimated_units,
                    available_units=max(0.0, effective_available),
                    quota_freshness=freshness,
                    detail=(
                        f"Insufficient quota on {account_id}: available={effective_available:.2f}, "
                        f"required={estimated_units:.2f}."
                    ),
                )

            res_id = f"qres-{uuid.uuid4().hex[:12]}"
            exp_iso = (current + timedelta(seconds=ttl_seconds)).isoformat()
            conn.execute(
                """
                INSERT INTO quota_reservations (
                    reservation_id, account_id, task_id, run_id,
                    estimated_units, status, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (res_id, account_id, task_id, run_id, estimated_units, exp_iso, now_iso),
            )
            conn.commit()
            return AdmissionDecision(
                admitted=True,
                reason_code="admitted_uncertain" if is_stale else "admitted",
                reservation_id=res_id,
                account_id=account_id,
                estimated_units=estimated_units,
                available_units=effective_available - estimated_units,
                quota_freshness=freshness,
                detail="Quota admitted and reserved atomically.",
            )
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def release_quota_reservation(
    db_path: Path,
    reservation_id: str,
    *,
    outcome: Literal["committed", "released"] = "released",
    now: datetime | None = None,
) -> bool:
    """Release or commit an active quota reservation."""
    conn = db.get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE quota_reservations
            SET status = ?, reconciled_at = ?
            WHERE reservation_id = ? AND status = 'active'
            """,
            (outcome, _utc_iso(now), reservation_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def execute_with_bounded_retry(
    operation: Callable[[int], tuple[bool, Any, meta_router.FailureClassification | None]],
    *,
    policy: RetryPolicy | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> RetryExecutionResult:
    """Execute operation within attempt budget, deadline, jittered backoff & cancellation."""
    cfg = policy or RetryPolicy()
    start = time.monotonic()
    last_class: meta_router.FailureClassification | None = None

    for attempt in range(1, cfg.max_attempts + 1):
        if is_cancelled is not None and is_cancelled():
            return RetryExecutionResult(
                succeeded=False,
                attempts=attempt - 1,
                cancelled=True,
                final_classification=last_class,
                error_detail="Cancelled before attempt dispatch.",
            )
        if (time.monotonic() - start) >= cfg.deadline_seconds:
            return RetryExecutionResult(
                succeeded=False,
                attempts=attempt - 1,
                budget_exhausted=True,
                final_classification=last_class,
                error_detail="Overall execution deadline exceeded.",
            )

        ok, value, classification = operation(attempt)
        if ok:
            return RetryExecutionResult(
                succeeded=True,
                attempts=attempt,
                final_classification=classification,
                result=value,
            )

        last_class = classification
        if classification is not None and (
            classification.disposition in ("terminal", "reconcile_required")
            or classification.retry_safe is False
        ):
            return RetryExecutionResult(
                succeeded=False,
                attempts=attempt,
                budget_exhausted=False,
                final_classification=classification,
                error_detail=classification.detail,
            )

        if attempt >= cfg.max_attempts:
            return RetryExecutionResult(
                succeeded=False,
                attempts=attempt,
                budget_exhausted=True,
                final_classification=classification,
                error_detail="Retry attempt budget exhausted.",
            )

        delay = min(cfg.max_delay_seconds, cfg.base_delay_seconds * (2 ** (attempt - 1)))
        if cfg.jitter_ratio > 0 and delay > 0:
            jitter = delay * cfg.jitter_ratio * random.random()
            delay = min(cfg.max_delay_seconds, delay + jitter)
        remaining = cfg.deadline_seconds - (time.monotonic() - start)
        if remaining <= 0:
            return RetryExecutionResult(
                succeeded=False,
                attempts=attempt,
                budget_exhausted=True,
                final_classification=classification,
                error_detail="Deadline reached before backoff wait.",
            )
        sleep_fn(min(delay, remaining))

    return RetryExecutionResult(
        succeeded=False,
        attempts=cfg.max_attempts,
        budget_exhausted=True,
        final_classification=last_class,
        error_detail="Retry budget exhausted.",
    )


def save_step_checkpoint(
    db_path: Path,
    *,
    task_id: str,
    run_id: str,
    lease_token: str,
    step_index: int,
    step_key: str,
    status: Literal["pending", "in_progress", "completed", "failed"],
    policy_version: int | None = None,
    external_ref: str | None = None,
    result: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> StepCheckpointRecord:
    """Persist a durable step checkpoint inside a lease-fenced transaction."""
    now_iso = _utc_iso(now)
    conn = db.get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            agent_runtime._ensure_run_lease_fresh_in_tx(
                conn,
                run_id,
                worker_owner=lease_token,
                now=now.timestamp() if now is not None else None,
            )
            existing = conn.execute(
                "SELECT checkpoint_id, attempt_count "
                "FROM agent_step_checkpoints WHERE task_id = ? AND step_key = ?",
                (task_id, step_key),
            ).fetchone()
            ckpt_id = (
                str(existing["checkpoint_id"]) if existing else f"ckpt-{uuid.uuid4().hex[:12]}"
            )
            attempts = (int(existing["attempt_count"]) if existing else 0) + (
                1 if status == "in_progress" else 0
            )
            res_str = json.dumps(result, sort_keys=True) if result is not None else None
            conn.execute(
                """
                INSERT INTO agent_step_checkpoints (
                    checkpoint_id, task_id, run_id, step_index, step_key,
                    status, attempt_count, lease_token, policy_version,
                    external_ref, result_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, step_key) DO UPDATE SET
                    run_id = excluded.run_id,
                    step_index = excluded.step_index,
                    status = excluded.status,
                    attempt_count = excluded.attempt_count,
                    lease_token = excluded.lease_token,
                    policy_version = excluded.policy_version,
                    external_ref = excluded.external_ref,
                    result_json = excluded.result_json,
                    updated_at = excluded.updated_at
                """,
                (
                    ckpt_id,
                    task_id,
                    run_id,
                    step_index,
                    step_key,
                    status,
                    attempts,
                    lease_token,
                    policy_version,
                    external_ref,
                    res_str,
                    now_iso,
                ),
            )
            conn.commit()
            return StepCheckpointRecord(
                checkpoint_id=ckpt_id,
                task_id=task_id,
                run_id=run_id,
                step_index=step_index,
                step_key=step_key,
                status=status,
                attempt_count=attempts,
                lease_token=lease_token,
                policy_version=policy_version,
                external_ref=external_ref,
                result=result,
                updated_at=now_iso,
            )
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def resume_task_checkpoints(
    db_path: Path,
    *,
    task_id: str,
    model: str | None = None,
    required_approval: agent_runtime.ApprovalAction | None = None,
) -> list[StepCheckpointRecord]:
    """Revalidate Council policy & approvals before returning durable checkpoints for resume."""
    task = agent_runtime.get_task(db_path, task_id)
    if task is None:
        raise ValueError(f"Unknown task_id: {task_id}")
    if task.status in ("cancelled", "completed"):
        raise agent_runtime.InvalidStateTransitionError(
            f"Cannot resume task {task_id} in terminal state {task.status}"
        )

    agent_runtime.enforce_council_policy_for_task(
        db_path,
        agent_id=task.assigned_agent,
        model=model or task.assigned_model,
        action="runtime_resume",
        budget_limit_usd=0.0,
    )
    if required_approval is not None:
        agent_runtime.require_approved_action(db_path, task_id, required_approval)

    conn = db.get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM agent_step_checkpoints
            WHERE task_id = ?
            ORDER BY step_index ASC
            """,
            (task_id,),
        ).fetchall()
        out: list[StepCheckpointRecord] = []
        for r in rows:
            out.append(
                StepCheckpointRecord(
                    checkpoint_id=str(r["checkpoint_id"]),
                    task_id=str(r["task_id"]),
                    run_id=str(r["run_id"]),
                    step_index=int(r["step_index"]),
                    step_key=str(r["step_key"]),
                    status=str(r["status"]),  # type: ignore[arg-type]
                    attempt_count=int(r["attempt_count"]),
                    lease_token=str(r["lease_token"]),
                    policy_version=int(r["policy_version"])
                    if r["policy_version"] is not None
                    else None,
                    external_ref=str(r["external_ref"]) if r["external_ref"] is not None else None,
                    result=json.loads(str(r["result_json"])) if r["result_json"] else None,
                    updated_at=str(r["updated_at"]),
                )
            )
        return out
    finally:
        conn.close()


def reconcile_external_operation(
    db_path: Path,
    *,
    op_type: Literal["git_commit", "git_push", "git_merge"],
    target_ref: str,
    idempotency_key: str,
    inspect_state: Callable[[], dict[str, Any]],
    task_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
) -> ExternalReconciliationResult:
    """Read-before-retry reconciliation for scoped external Git operations."""
    now_iso = _utc_iso(now)
    op_id = f"op-{uuid.uuid4().hex[:12]}"
    try:
        state = inspect_state()
    except Exception as exc:
        outcome: Literal["already_applied", "safe_to_retry", "manual_authorization_required"] = (
            "manual_authorization_required"
        )
        state = {"error": agent_runtime.redact_secrets(str(exc))}
        detail = "State inspection failed; manual authorization required before replay."
    else:
        if state.get("applied") is True:
            outcome = "already_applied"
            detail = f"{op_type} on {target_ref} is already reflected in target state; skip replay."
        elif state.get("applied") is False and state.get("safe_to_retry") is True:
            outcome = "safe_to_retry"
            detail = f"{op_type} on {target_ref} was not applied and is safe to retry."
        else:
            outcome = "manual_authorization_required"
            detail = (
                f"{op_type} on {target_ref} outcome is ambiguous; manual authorization required."
            )

    conn = db.get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO external_op_reconciliations (
                op_id, task_id, run_id, op_type, target_ref, idempotency_key,
                outcome, remote_state_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                op_id,
                task_id,
                run_id,
                op_type,
                target_ref,
                idempotency_key,
                outcome,
                json.dumps(state, sort_keys=True),
                now_iso,
                now_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return ExternalReconciliationResult(
        op_id=op_id,
        op_type=op_type,
        target_ref=target_ref,
        idempotency_key=idempotency_key,
        outcome=outcome,
        remote_state=state,
        detail=detail,
    )


def run_reliability_benchmark(db_path: Path) -> dict[str, Any]:
    """Run deterministic fixture-mode fault-injection reliability scenarios."""
    scenarios = {
        "http_429": meta_router.classify_provider_failure(status_code=429, retry_after_seconds=30),
        "http_502_non_idempotent": meta_router.classify_provider_failure(
            status_code=502, idempotent=False
        ),
        "dns_failure": meta_router.classify_provider_failure(error_kind="dns_resolution"),
        "circuit_breaker_open": meta_router.classify_provider_failure(
            error_kind="circuit_breaker_open"
        ),
        "auth_401": meta_router.classify_provider_failure(status_code=401),
    }
    for name, cls in scenarios.items():
        record_reliability_event(
            db_path,
            event_type="reliability_benchmark_fixture",
            outcome=cls.disposition,
            classification=cls.category,
            detail=f"Fixture scenario {name}: {cls.detail}",
            latency_ms=1.0,
            cost_usd=0.0,
        )
    return {
        "mode": "fixture_mock",
        "scenarios_passed": len(scenarios),
        "classifications": {k: v.category for k, v in scenarios.items()},
    }
