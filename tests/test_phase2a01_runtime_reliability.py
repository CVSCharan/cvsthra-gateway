"""Phase 2A-01 qualification tests: runtime reliability, admission, checkpoints & reconciliation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src import (
    agent_runtime,
    council_constitution,
    council_permissions,
    db,
    meta_router,
    provider_pool,
    runtime_reliability,
)


def _seed_account(
    db_path: Path,
    account_id: str,
    *,
    remaining_requests: float | None = 5.0,
    observed_at: datetime | None = None,
    health_status: str = "healthy",
    cooldown_until: str | None = None,
    billing_class: str = "free_inference",
) -> None:
    now = observed_at or datetime.now(timezone.utc)
    conn = db.get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO provider_accounts (
                id, provider, auth_type, billing_class, label,
                priority, status, credential_ref, source, created_at, updated_at
            ) VALUES (
                ?, 'openrouter', 'api_key', ?, ?, 100, 'active',
                'env:OPENROUTER_API_KEY', 'manual', ?, ?
            )
            """,
            (account_id, billing_class, account_id, now.isoformat(), now.isoformat()),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO provider_account_health (
                account_id, health_status, cooldown_until, updated_at
            ) VALUES (?, ?, ?, ?)
            """,
            (account_id, health_status, cooldown_until, now.isoformat()),
        )
        if remaining_requests is not None:
            conn.execute(
                """
                INSERT OR REPLACE INTO provider_account_usage (
                    account_id, window_type, remaining_value, confidence,
                    source_provenance, observed_at
                ) VALUES (?, 'daily', ?, 'verified', 'test', ?)
                """,
                (account_id, remaining_requests, now.isoformat()),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_council_task(db_path: Path, *, agent_id: str = "agent-rel") -> tuple[str, str, str]:
    council_constitution.create_constitution(
        db_path,
        created_by="owner",
        changes_summary="Initial test constitution",
        payload={"rules": ["free-first"]},
    )
    council_permissions.create_permission_profile(
        db_path,
        agent_id=agent_id,
        created_by="owner",
        allowed_tools=["runtime_resume", "git_push"],
        allowed_actions=["runtime_resume", "git_push"],
        allowed_models=["openrouter/free"],
        max_budget_usd=5.0,
    )
    task = agent_runtime.create_task(
        db_path,
        workspace_id="ws-rel",
        objective="Verify step resume",
        policy=agent_runtime.RuntimePolicy(
            workspace_root=str(db_path.parent),
        ),
        assigned_agent=agent_id,
        assigned_model="openrouter/free",
    )
    run = agent_runtime.claim_task_run(db_path, task.id, worker_owner="worker-1")
    return task.id, run.id, run.worker_owner


def test_quota_admission_exhausted_stale_unknown_and_paid_blocked(tmp_path: Path) -> None:
    db_path = tmp_path / "gw.db"
    db.init_db(db_path)
    now = datetime.now(timezone.utc)

    _seed_account(db_path, "acct-empty", remaining_requests=0.0, observed_at=now)
    d_empty = runtime_reliability.admit_and_reserve_quota(db_path, account_id="acct-empty", now=now)
    assert not d_empty.admitted and d_empty.reason_code == "quota_exhausted"

    _seed_account(db_path, "acct-unknown", remaining_requests=None, observed_at=now)
    d_unk = runtime_reliability.admit_and_reserve_quota(db_path, account_id="acct-unknown", now=now)
    assert not d_unk.admitted and d_unk.reason_code == "quota_unknown_blocked"
    d_unk_ok = runtime_reliability.admit_and_reserve_quota(
        db_path, account_id="acct-unknown", allow_uncertain_quota=True, now=now
    )
    assert d_unk_ok.admitted and d_unk_ok.reason_code == "admitted_uncertain"

    _seed_account(
        db_path,
        "acct-stale",
        remaining_requests=5.0,
        observed_at=now - timedelta(hours=3),
    )
    d_stale = runtime_reliability.admit_and_reserve_quota(db_path, account_id="acct-stale", now=now)
    assert not d_stale.admitted and d_stale.reason_code == "quota_stale_blocked"

    d_paid = runtime_reliability.admit_and_reserve_quota(
        db_path,
        account_id="acct-empty",
        is_paid_account=True,
        paid_fallback_permitted=False,
        now=now,
    )
    assert not d_paid.admitted and d_paid.reason_code == "paid_fallback_blocked"

    d_council = runtime_reliability.admit_and_reserve_quota(
        db_path, account_id="acct-empty", council_allowed=False, now=now
    )
    assert not d_council.admitted and d_council.reason_code == "council_policy_denied"


def test_concurrent_quota_reservations_prevent_oversubscription(tmp_path: Path) -> None:
    db_path = tmp_path / "gw.db"
    db.init_db(db_path)
    now = datetime.now(timezone.utc)
    _seed_account(db_path, "acct-conc", remaining_requests=2.0, observed_at=now)

    def _try(_: int) -> bool:
        return runtime_reliability.admit_and_reserve_quota(
            db_path, account_id="acct-conc", estimated_units=1.0, now=now
        ).admitted

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_try, range(4)))

    assert sum(1 for r in results if r) == 2


def test_circuit_breaker_and_failure_classifications(tmp_path: Path) -> None:
    db_path = tmp_path / "gw.db"
    db.init_db(db_path)
    now = datetime.now(timezone.utc)
    _seed_account(
        db_path,
        "acct-cb",
        remaining_requests=10.0,
        observed_at=now,
        health_status="cooldown",
        cooldown_until=(now + timedelta(minutes=5)).isoformat(),
    )
    d_cb = runtime_reliability.admit_and_reserve_quota(db_path, account_id="acct-cb", now=now)
    assert not d_cb.admitted and d_cb.reason_code == "circuit_breaker_open"

    c_429 = meta_router.classify_provider_failure(status_code=429, retry_after_seconds=15, now=now)
    assert c_429.category == "rate_limit_429" and c_429.disposition == "transient"

    c_dns = meta_router.classify_provider_failure(error_kind="dns_resolution", now=now)
    assert c_dns.category == "dns_resolution_failure" and c_dns.scope == "network"

    c_502 = meta_router.classify_provider_failure(status_code=502, idempotent=False, now=now)
    assert c_502.category == "upstream_502_503_504" and c_502.disposition == "reconcile_required"

    c_401 = meta_router.classify_provider_failure(status_code=401, now=now)
    assert c_401.category == "auth_401" and c_401.disposition == "terminal"

    c_open = meta_router.classify_provider_failure(error_kind="circuit_breaker_open", now=now)
    assert c_open.category == "circuit_breaker_open" and c_open.retry_safe is False


def test_bounded_retry_budgets_terminal_and_cancellation() -> None:
    calls = 0

    def _auth_fail(attempt: int):
        nonlocal calls
        calls = attempt
        return False, None, meta_router.classify_provider_failure(status_code=401)

    res_term = runtime_reliability.execute_with_bounded_retry(
        _auth_fail,
        policy=runtime_reliability.RetryPolicy(max_attempts=5, base_delay_seconds=0.0),
        sleep_fn=lambda _: None,
    )
    assert not res_term.succeeded and calls == 1 and not res_term.budget_exhausted

    transient_calls = 0

    def _429_fail(attempt: int):
        nonlocal transient_calls
        transient_calls = attempt
        return False, None, meta_router.classify_provider_failure(status_code=429)

    res_exhaust = runtime_reliability.execute_with_bounded_retry(
        _429_fail,
        policy=runtime_reliability.RetryPolicy(max_attempts=3, base_delay_seconds=0.0),
        sleep_fn=lambda _: None,
    )
    assert not res_exhaust.succeeded and transient_calls == 3 and res_exhaust.budget_exhausted

    res_cancel = runtime_reliability.execute_with_bounded_retry(
        _429_fail,
        policy=runtime_reliability.RetryPolicy(max_attempts=3),
        is_cancelled=lambda: True,
        sleep_fn=lambda _: None,
    )
    assert res_cancel.cancelled and res_cancel.attempts == 0


def test_health_aware_fallback_preserves_council_allowlist() -> None:
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    acct1 = provider_pool.ProviderAccountRecord(
        id="acct-1",
        provider="openrouter",
        auth_type="api_key",
        billing_class="free_inference",
        label="acct-1",
        priority=100,
        status="active",
        requires_payment_method=False,
        credential_ref="env:ORP_PROVIDER_K1",
        credential_present=True,
        source="manual",
        health=provider_pool.HealthObservation(health_status="healthy", updated_at=now_iso),
        created_at=now_iso,
        updated_at=now_iso,
    )
    acct2 = provider_pool.ProviderAccountRecord(
        id="acct-2",
        provider="openrouter",
        auth_type="api_key",
        billing_class="free_inference",
        label="acct-2",
        priority=100,
        status="active",
        requires_payment_method=False,
        credential_ref="env:ORP_PROVIDER_K2",
        credential_present=True,
        source="manual",
        health=provider_pool.HealthObservation(health_status="healthy", updated_at=now_iso),
        created_at=now_iso,
        updated_at=now_iso,
    )
    decision = meta_router.select_health_aware_fallback(
        [acct1, acct2],
        meta_router.RoutingRequest(requested_model="openai/gpt-4o", free_only=True),
        excluded_account_ids={"acct-1"},
        allowed_models=["openrouter/free"],
        now=now,
    )
    assert decision.selected_account_id is None
    assert "council_model_not_allowed" in decision.reason_codes


def test_durable_step_checkpoint_resume_and_lease_fencing(tmp_path: Path) -> None:
    db_path = tmp_path / "gw.db"
    db.init_db(db_path)
    task_id, run_id, lease_token = _seed_council_task(db_path)

    ckpt0 = runtime_reliability.save_step_checkpoint(
        db_path,
        task_id=task_id,
        run_id=run_id,
        lease_token=lease_token,
        step_index=0,
        step_key="prepare_patch",
        status="completed",
        policy_version=1,
        result={"files": ["src/a.py"]},
    )
    assert ckpt0.status == "completed"

    with pytest.raises(agent_runtime.RuntimeSecurityError):
        runtime_reliability.save_step_checkpoint(
            db_path,
            task_id=task_id,
            run_id=run_id,
            lease_token="stale-token",
            step_index=1,
            step_key="commit",
            status="in_progress",
        )

    resumed = runtime_reliability.resume_task_checkpoints(
        db_path, task_id=task_id, model="openrouter/free"
    )
    assert len(resumed) == 1 and resumed[0].step_key == "prepare_patch"


def test_external_operation_reconciliation_and_benchmark(tmp_path: Path) -> None:
    db_path = tmp_path / "gw.db"
    db.init_db(db_path)

    r_applied = runtime_reliability.reconcile_external_operation(
        db_path,
        op_type="git_push",
        target_ref="origin/feat/test",
        idempotency_key="push-1",
        inspect_state=lambda: {"applied": True, "remote_sha": "abc123"},
    )
    assert r_applied.outcome == "already_applied"

    r_retry = runtime_reliability.reconcile_external_operation(
        db_path,
        op_type="git_push",
        target_ref="origin/feat/test",
        idempotency_key="push-2",
        inspect_state=lambda: {"applied": False, "safe_to_retry": True},
    )
    assert r_retry.outcome == "safe_to_retry"

    r_ambig = runtime_reliability.reconcile_external_operation(
        db_path,
        op_type="git_merge",
        target_ref="main",
        idempotency_key="merge-3",
        inspect_state=lambda: (_ for _ in ()).throw(RuntimeError("sk-or-v1-secret-1234567890")),
    )
    assert r_ambig.outcome == "manual_authorization_required"
    assert "sk-or-v1-secret-1234567890" not in str(r_ambig.remote_state)

    bench = runtime_reliability.run_reliability_benchmark(db_path)
    assert bench["mode"] == "fixture_mock" and bench["scenarios_passed"] == 5


@pytest.mark.parametrize("from_version", [0, 1, 2, 3, 4, 5, 6])
def test_schema_v7_migration_from_all_prior_versions(tmp_path: Path, from_version: int) -> None:
    db_path = tmp_path / f"migrate_v{from_version}.db"
    conn = db.get_connection(db_path)
    try:
        if from_version >= 1:
            db._apply_v1_schema(conn)
        if from_version >= 2:
            db._apply_v2_schema(conn)
        if from_version >= 3:
            db._apply_v3_schema(conn)
        if from_version >= 4:
            db._apply_v4_schema(conn)
        if from_version >= 5:
            db._apply_v5_schema(conn)
        if from_version >= 6:
            db._apply_v6_schema(conn)
        conn.execute(f"PRAGMA user_version = {from_version}")
        conn.commit()
    finally:
        conn.close()

    db.init_db(db_path)
    assert db.get_schema_version(db_path) == 7
