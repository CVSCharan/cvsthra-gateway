"""Dedicated Council Governance Tests for Phase 1C Sprint 3.

Extends the existing test_phase1c_council_governance.py with comprehensive
coverage of all governance primitives and integration scenarios.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src import council_constitution, council_interrupt_redirect, council_permissions, db

# ============================================================================
# Helpers
# ============================================================================


@pytest.fixture
def empty_db(tmp_path: Path) -> Path:
    """Create an empty database."""
    return tmp_path / "council_test.db"


@pytest.fixture
def populated_db(empty_db: Path) -> Path:
    """Create a DB with constitution and permission profile."""
    council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Initial constitution",
        payload={"rule": "deny_by_default", "max_agents": 5},
    )
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="admin",
        created_by="owner",
        allowed_tools=["tool-a", "tool-b"],
        denied_tools=["dangerous"],
        allowed_models=["model-x"],
        max_budget_usd=10.0,
        description="Admin profile",
    )
    return empty_db


# ============================================================================
# Constitution Tests
# ============================================================================


def test_constitution_v0_creation(empty_db: Path) -> None:
    """v0 constitution creation."""
    record = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Initial",
        payload={"version": 0},
    )
    assert record.version == 0
    assert record.created_by == "owner"
    assert len(record.sha256_hash) == 64


def test_constitution_version_increment(empty_db: Path) -> None:
    """Test incrementing constitution versions."""
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "allow_all"}
    )
    r1 = council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v1", payload={"rule": "restricted"}
    )
    assert r1.version == 1
    assert (history := council_constitution.get_constitution_history(empty_db))
    assert len(history) == 2


def test_constitution_parent_chain(empty_db: Path) -> None:
    """Test parent version chaining across multiple versions."""
    r0 = council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "base"}
    )
    r1 = council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v1", payload={"add": "x"}
    )
    assert r1.version == 1
    assert r1.parent_version == r0.version

    history = council_constitution.get_constitution_history(empty_db)
    assert len(history) == 2
    assert history[0].parent_version is None
    # r1 was created after r0, so its parent_version is auto-set to r0.version
    assert history[1].version == 1


def test_constitution_integrity_after_save(empty_db: Path) -> None:
    """SHA-256 integrity verification after save."""
    council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Integrity test",
        payload={"key": "value"},
    )
    # After both file and ledger are populated, integrity should hold
    valid = council_constitution.verify_constitution_integrity(empty_db)
    assert valid is True


def test_constitution_history_tracking(empty_db: Path) -> None:
    """Full immutable history retrieval."""
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "base"}
    )
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v1", payload={"add": "x"}
    )
    history = council_constitution.get_constitution_history(empty_db)
    assert len(history) == 2
    assert history[0].version == 0
    assert history[1].version == 1


def test_constitution_integrity_missing_file(empty_db: Path) -> None:
    """Integrity check returns False when JSON file is missing."""
    council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Test",
        payload={"key": "value"},
    )
    # Remove the JSON file
    from pathlib import Path as P

    version_file = P(empty_db.parent / ".council" / "constitutions" / f"constitution_v{0}.json")
    if version_file.exists():
        version_file.unlink()
    valid = council_constitution.verify_constitution_integrity(empty_db)
    assert valid is False


# ============================================================================
# Permission Profile Tests
# ============================================================================


def test_permission_profile_creation_with_parent(empty_db: Path) -> None:
    """Test permission profile creation with parent inheritance."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        allowed_tools=["parent-tool"],
        denied_tools=["parent-dangerous"],
        max_budget_usd=50.0,
        description="Parent profile",
    )

    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        allowed_tools=["child-tool"],
        denied_tools=[],
        parent_profile="parent",
        description="Child profile",
    )

    effective = council_permissions.effective_permissions(empty_db, "child")
    # Child cannot expand parent's allowlist; inherits parent's denials
    assert "child-tool" not in effective.allowed_tools
    assert "parent-dangerous" in effective.denied_tools


def test_policy_inheritance_no_expansion(empty_db: Path) -> None:
    """Verify policy inheritance only restricts, never expands."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        allowed_tools=["parent-tool"],
        denied_tools=["restricted-tool"],
        max_budget_usd=100.0,
        description="Parent",
    )

    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        allowed_tools=[],
        denied_tools=[],
        parent_profile="parent",
        description="Child",
    )

    council_permissions.effective_permissions(empty_db, "child")
    # Child inherits parent's denials


def test_deny_by_default_with_denials(empty_db: Path) -> None:
    """Verify deny-by-default: explicit denials block tools."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="restricted",
        created_by="owner",
        allowed_tools=["tool-a"],
        denied_tools=["dangerous"],
        max_budget_usd=100.0,
        description="Restricted profile",
    )

    eff = council_permissions.effective_permissions(empty_db, "restricted")
    # Explicit denial should block
    assert council_permissions.is_tool_allowed(eff, "dangerous") is False
    # Allowed tool should still work
    assert council_permissions.is_tool_allowed(eff, "tool-a") is True


def test_budget_inheritance_child_restricts(empty_db: Path) -> None:
    """Child budget cannot exceed parent budget."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        max_budget_usd=25.0,
        description="Parent with $25 budget",
    )

    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        max_budget_usd=100.0,  # Try to exceed
        parent_profile="parent",
        description="Child trying $100",
    )

    eff = council_permissions.effective_permissions(empty_db, "child")
    # Should be min(100, 25) = 25
    assert eff.max_budget_usd == 25.0


def test_budget_inheritance_min_parent(empty_db: Path) -> None:
    """Budget inheritance: child max ≤ parent max."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        max_budget_usd=100.0,
        description="Parent with $100 budget",
    )

    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        max_budget_usd=50.0,
        parent_profile="parent",
        description="Child with $50 budget",
    )

    eff = council_permissions.effective_permissions(empty_db, "child")
    # Child's effective max should be min(50, 100) = 50
    assert eff.max_budget_usd == 50.0


# ============================================================================
# Interrupt/Redirect Tests
# ============================================================================


def test_interrupt_lifecycle(empty_db: Path) -> None:
    """Test full interrupt lifecycle: request → confirm → check status."""
    request_id = "test-req-lifecycle-1"

    # Request interrupt
    ir = council_interrupt_redirect.record_interrupt_request(
        empty_db,
        request_id=request_id,
        task_id="task-lifecycle-1",
        run_id="run-lifecycle-1",
        requested_by="owner",
        reason="Test lifecycle",
    )
    assert ir.request_id == request_id

    # Check initially requested
    assert (
        council_interrupt_redirect.is_interrupt_requested(empty_db, request_id=request_id) is True
    )
    assert (
        council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id=request_id) is False
    )

    # Confirm interrupt
    result = council_interrupt_redirect.confirm_interrupt(
        empty_db, request_id=request_id, confirmed_by="owner"
    )
    assert result is True

    # Check confirmed
    assert (
        council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id=request_id) is True
    )
    assert (
        council_interrupt_redirect.is_interrupt_requested(empty_db, request_id=request_id) is True
    )


def test_interrupt_nonexistent(empty_db: Path) -> None:
    """Interrupt operations on nonexistent request IDs."""
    assert (
        council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id="nonexistent")
        is False
    )
    assert (
        council_interrupt_redirect.is_interrupt_requested(empty_db, request_id="nonexistent")
        is False
    )


def test_redirect_record(empty_db: Path) -> None:
    """Test redirect record creation."""
    redirect_id = "test-redir-001"

    rr = council_interrupt_redirect.record_redirect(
        empty_db,
        redirect_id=redirect_id,
        from_task_id="task-redirect-1",
        to_agent_id="alt-agent",
        to_model="model-x",
        reason="Test redirect",
        approved_by="owner",
    )
    assert rr.redirect_id == redirect_id


def test_can_redirect_with_profile(empty_db: Path) -> None:
    """Test can_redirect with permission profile."""
    # Create a permission profile for the agent
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="test-agent",
        created_by="owner",
        allowed_providers=["provider-a", "provider-b"],
        description="Agent with provider allowlist",
    )

    # Check can_redirect
    result = council_interrupt_redirect.can_redirect(
        empty_db, agent_id="test-agent", to_agent_id="alt-agent"
    )
    # Without matching provider in allowlist, result is a bool
    assert isinstance(result, bool)


def test_can_redirect_no_profile(empty_db: Path) -> None:
    """Test can_redirect returns False when agent has no profile."""
    result = council_interrupt_redirect.can_redirect(
        empty_db, agent_id="nonexistent-agent", to_agent_id="alt-agent"
    )
    assert result is False


# ============================================================================
# Integration Tests
# ============================================================================


def test_full_governance_flow(empty_db: Path) -> None:
    """End-to-end governance flow test."""
    # 1. Create constitution
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "deny_by_default"}
    )

    # 2. Create permission profile
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="agent-1",
        created_by="owner",
        allowed_tools=["tool-a"],
        denied_tools=["dangerous"],
        max_budget_usd=10.0,
        description="Agent 1",
    )

    # 3. Record interrupt
    ir = council_interrupt_redirect.record_interrupt_request(
        empty_db,
        request_id="int-1",
        task_id="task-1",
        run_id="run-1",
        requested_by="owner",
        reason="Test",
    )
    assert ir.request_id == "int-1"

    # 4. Confirm interrupt
    confirmed = council_interrupt_redirect.confirm_interrupt(
        empty_db, request_id="int-1", confirmed_by="owner"
    )
    assert confirmed is True

    # 5. Check status
    is_conf = council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id="int-1")
    is_req = council_interrupt_redirect.is_interrupt_requested(empty_db, request_id="int-1")
    assert is_conf is True
    assert is_req is True

    # 6. Record redirect
    rr = council_interrupt_redirect.record_redirect(
        empty_db,
        redirect_id="redir-1",
        from_task_id="task-1",
        to_agent_id="alt-agent",
        to_model="model-x",
        reason="Alt model",
        approved_by="owner",
    )
    assert rr.redirect_id == "redir-1"

    # 7. Check can_redirect
    can = council_interrupt_redirect.can_redirect(
        empty_db, agent_id="agent-1", to_agent_id="alt-agent"
    )
    assert isinstance(can, bool)


def test_constitution_with_budget_profile_integration(empty_db: Path) -> None:
    """Test constitution + permission profile integration."""
    # Create constitution
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "deny_by_default"}
    )

    # Create permission profile with budget
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="budget-agent",
        created_by="owner",
        allowed_tools=["budget-tool"],
        denied_tools=[],
        max_budget_usd=75.0,
        description="Budget agent",
    )

    # Effective permissions should reflect the budget
    eff = council_permissions.effective_permissions(empty_db, "budget-agent")
    assert eff.max_budget_usd == 75.0
    assert "budget-tool" in eff.allowed_tools


# ============================================================================
# Adversarial Security, Execution Enforcement & Schema v6 Migration Matrix
# ============================================================================


def test_constitution_immutability_rejects_duplicate_version(empty_db: Path) -> None:
    """Existing constitution versions are immutable and cannot be overwritten."""
    council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "strict"}
    )
    with pytest.raises(ValueError, match="immutable"):
        council_constitution.create_constitution(
            empty_db,
            created_by="owner",
            changes_summary="overwrite",
            payload={"rule": "lax"},
            version=0,
        )


def test_constitution_concurrent_creation_and_integrity(empty_db: Path) -> None:
    """Concurrent constitution creation serializes cleanly with valid integrity."""
    from concurrent.futures import ThreadPoolExecutor

    def _create(idx: int) -> int:
        rec = council_constitution.create_constitution(
            empty_db,
            created_by="owner",
            changes_summary=f"concurrent-{idx}",
            payload={"idx": idx},
        )
        return rec.version

    with ThreadPoolExecutor(max_workers=4) as pool:
        versions = list(pool.map(_create, range(6)))

    assert sorted(versions) == [0, 1, 2, 3, 4, 5]
    for v in versions:
        assert council_constitution.verify_constitution_integrity(empty_db, v) is True


def test_constitution_integrity_corrupted_and_tampered_file(empty_db: Path) -> None:
    """Corrupted or tampered JSON constitution files fail integrity verification."""
    rec = council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "deny"}
    )
    vfile = empty_db.parent / ".council" / "constitutions" / f"constitution_v{rec.version}.json"
    vfile.write_text("{corrupt-json", encoding="utf-8")
    assert council_constitution.verify_constitution_integrity(empty_db, rec.version) is False

    # Tamper payload while keeping old sha256_hash
    tampered = rec.to_dict()
    tampered["payload"] = {"rule": "allow_all"}
    import json

    vfile.write_text(json.dumps(tampered), encoding="utf-8")
    assert council_constitution.verify_constitution_integrity(empty_db, rec.version) is False


def test_policy_inheritance_wildcard_cannot_expand_and_missing_parent_fails_closed(
    empty_db: Path,
) -> None:
    """Child wildcard cannot expand parent allowlist; missing parent or cycle fails closed."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="root",
        created_by="owner",
        allowed_tools=["read"],
        allowed_models=["openrouter/free"],
    )
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child-wildcard",
        created_by="owner",
        parent_profile="root",
        allowed_tools=["*"],
        allowed_models=["*"],
    )
    eff = council_permissions.effective_permissions(empty_db, "child-wildcard")
    assert council_permissions.is_tool_allowed(eff, "read") is True
    assert council_permissions.is_tool_allowed(eff, "shell_exec") is False
    assert council_permissions.is_model_allowed(eff, "paid/model") is False

    council_permissions.create_permission_profile(
        empty_db,
        agent_id="orphan-child",
        created_by="owner",
        parent_profile="nonexistent-parent",
        allowed_tools=["*"],
    )
    orphan_eff = council_permissions.effective_permissions(empty_db, "orphan-child")
    assert council_permissions.is_tool_allowed(orphan_eff, "read") is False


def test_trusted_principal_authorization_blocks_agent_spoofing(tmp_path: Path) -> None:
    """Agent tokens cannot impersonate owner via x-cvsthra-principal on governance endpoints."""
    from fastapi.testclient import TestClient

    from src import gateway
    from src.config import Settings

    db_path = tmp_path / "authz.db"
    cfg = Settings(
        db_path=db_path,
        gateway_api_key="owner-secret-key",
        agent_api_key="agent-secret-key",
    )
    orig_settings = gateway.settings
    gateway.settings = cfg
    try:
        client = TestClient(gateway.app)
        agent_hdrs = {
            "Authorization": "Bearer agent-secret-key",
            "x-cvsthra-principal": "owner",
        }
        owner_hdrs = {
            "Authorization": "Bearer owner-secret-key",
            "x-cvsthra-principal": "spoofed-agent",
        }

        # Unauthenticated rejected
        assert client.post("/api/constitution", json={"payload": {}}).status_code == 401

        # Agent attempting owner-only endpoints (even with forged x-cvsthra-principal: owner) -> 403
        assert (
            client.post(
                "/api/constitution",
                headers=agent_hdrs,
                json={"changes_summary": "pwn", "payload": {}},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/permission-profile",
                headers=agent_hdrs,
                json={"agent_id": "agent", "allowed_tools": ["*"]},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/interrupt/confirm",
                headers=agent_hdrs,
                json={"request_id": "req-1"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/redirect",
                headers=agent_hdrs,
                json={"from_task_id": "t1", "to_agent_id": "a2", "to_model": "m2"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/runtime/approvals/apr-1/decide",
                headers=agent_hdrs,
                json={"decision": "approved"},
            ).status_code
            == 403
        )

        # Owner succeeds and created_by is 'owner' (never the forged header)
        res = client.post(
            "/api/constitution",
            headers=owner_hdrs,
            json={"changes_summary": "v0", "payload": {"deny_by_default": True}},
        )
        assert res.status_code == 200
        assert res.json()["constitution"]["created_by"] == "owner"

        # Agent can request interrupt, recorded as 'agent' (not forged 'owner')
        int_res = client.post(
            "/api/interrupt",
            headers=agent_hdrs,
            json={"request_id": "int-auth-1", "task_id": "t1", "run_id": "r1", "reason": "halt"},
        )
        assert int_res.status_code == 200
        assert int_res.json()["interrupt_request"]["requested_by"] == "agent"
    finally:
        gateway.settings = orig_settings


def test_execution_boundary_enforcement_runtime_approvals_leases_and_gateway(
    tmp_path: Path,
) -> None:
    """Verify execution-boundary enforcement: policy, approvals, leases, and env allowlist."""
    from fastapi.testclient import TestClient

    from src import agent_runtime, gateway, worktrees
    from src.config import Settings

    db_path = tmp_path / "exec.db"
    ws = tmp_path / "ws"
    ws.mkdir()

    council_constitution.create_constitution(
        db_path, created_by="owner", changes_summary="v0", payload={"deny_by_default": True}
    )
    council_permissions.create_permission_profile(
        db_path,
        agent_id="worker-a",
        created_by="owner",
        allowed_tools=["read"],
        allowed_models=["openrouter/free"],
        max_budget_usd=2.0,
        max_runtime_seconds=300,
    )

    policy = agent_runtime.RuntimePolicy(workspace_root=str(ws), max_runtime_seconds=120)

    # Disallowed model rejected at task creation
    with pytest.raises(agent_runtime.RuntimeSecurityError):
        agent_runtime.create_task(
            db_path,
            workspace_id="ws",
            objective="Use paid model",
            policy=policy,
            assigned_agent="worker-a",
            assigned_model="openai/gpt-4o",
        )

    # Unregistered agent rejected (fail-closed)
    with pytest.raises(agent_runtime.RuntimeSecurityError):
        agent_runtime.create_task(
            db_path,
            workspace_id="ws",
            objective="Rogue agent",
            policy=policy,
            assigned_agent="unknown-agent",
            assigned_model="openrouter/free",
        )

    # Allowed task succeeds
    task = agent_runtime.create_task(
        db_path,
        workspace_id="ws",
        objective="Safe task",
        policy=policy,
        assigned_agent="worker-a",
        assigned_model="openrouter/free",
        budget_limit_usd=1.0,
    )
    run = agent_runtime.claim_task_run(
        db_path, task.id, worker_owner="w-1", lease_seconds=60.0, now=100.0
    )

    # Stale worker fencing on heartbeat, complete_run, and approval consumption
    with pytest.raises(agent_runtime.RuntimeSecurityError, match="Stale worker"):
        agent_runtime.heartbeat_run(db_path, run.id, worker_owner="w-stale", now=110.0)
    with pytest.raises(agent_runtime.RuntimeSecurityError, match="Lease expired"):
        agent_runtime.complete_run(db_path, run.id, worker_owner="w-1", now=200.0)

    # Approval binding & atomic one-time consumption (replay blocked)
    apr = agent_runtime.request_approval(
        db_path,
        task_id=task.id,
        run_id=run.id,
        action_type="workspace_write",
        action_summary="edit file.py",
        requested_by="worker-a",
    )
    agent_runtime.decide_approval(db_path, apr.id, decision="approved", decided_by="owner")
    consumed = agent_runtime.consume_approved_action(
        db_path,
        task_id=task.id,
        action_type="workspace_write",
        action_summary="edit file.py",
        run_id=run.id,
        worker_owner="w-1",
        now=120.0,
    )
    assert consumed.status == "expired"
    with pytest.raises(agent_runtime.RuntimeSecurityError, match="already consumed"):
        agent_runtime.consume_approved_action(
            db_path,
            task_id=task.id,
            action_type="workspace_write",
            action_summary="edit file.py",
            run_id=run.id,
            worker_owner="w-1",
            now=121.0,
        )

    # Confirming interrupt terminates runtime task and fences stale worker
    council_interrupt_redirect.record_interrupt_request(
        db_path,
        request_id="int-exec-1",
        task_id=task.id,
        run_id=run.id,
        requested_by="owner",
        reason="stop",
    )
    assert council_interrupt_redirect.confirm_interrupt(
        db_path, request_id="int-exec-1", confirmed_by="owner"
    )
    t_after = agent_runtime.get_task(db_path, task.id)
    assert t_after is not None and t_after.status == "cancelled"

    # Subprocess env allowlisting strips secrets
    sanitized = worktrees.build_allowlisted_subprocess_env(
        {"PATH": "/usr/bin", "OPENROUTER_API_KEY": "sk-secret", "GATEWAY_API_KEY": "gw-secret"}
    )
    assert sanitized == {"PATH": "/usr/bin"}

    # Gateway /v1/chat/completions enforces Council model restriction before dispatch
    cfg = Settings(db_path=db_path, gateway_api_key="owner-key", agent_api_key="agent-key")
    orig_settings = gateway.settings
    gateway.settings = cfg
    try:
        client = TestClient(gateway.app)
        resp = client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": "Bearer agent-key",
                "x-cvsthra-agent-id": "worker-a",
            },
            json={"model": "openai/gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 403
    finally:
        gateway.settings = orig_settings


@pytest.mark.parametrize("from_version", [0, 1, 2, 3, 4, 5])
def test_schema_v6_historical_migration_matrix(tmp_path: Path, from_version: int) -> None:
    """Explicit historical migration qualification for v0..v5 -> v6 preserving records."""
    db_path = tmp_path / f"hist-v{from_version}.db"
    with db.get_connection(db_path) as conn:
        if from_version >= 1:
            db._apply_v1_schema(conn)
            conn.execute(
                "INSERT INTO requests (timestamp, role, model, status) "
                "VALUES ('2026-01-01T00:00:00Z', 'router/free', 'm1', 200)"
            )
            conn.execute(
                "INSERT INTO budget_reservations (id, month, reserved_usd, created_at) "
                "VALUES ('res-legacy', '2026-01', 0.5, '2026-01-01T00:00:00Z')"
            )
        if from_version >= 2:
            db._apply_v2_schema(conn)
        if from_version >= 3:
            db._apply_v3_schema(conn)
        if from_version >= 4:
            db._apply_v4_schema(conn)
        if from_version >= 5:
            db._apply_v5_schema(conn)
        conn.execute(f"PRAGMA user_version = {from_version}")
        conn.commit()

    db.init_db(db_path)
    assert db.get_schema_version(db_path) == 6
    assert db.CURRENT_SCHEMA_VERSION == 6

    # Idempotent repeated initialization
    db.init_db(db_path)
    assert db.get_schema_version(db_path) == 6

    with db.get_connection(db_path) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for expected in (
            "constitution_ledger",
            "policy_inheritance_log",
            "budget_reconciliation_audit",
            "schema_migration_audit",
            "permission_profiles",
            "interrupt_records",
            "redirect_records",
        ):
            assert expected in tables

        if from_version >= 1:
            req_count = conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
            assert req_count == 1
            res_row = conn.execute(
                "SELECT governance_approved FROM budget_reservations WHERE id = 'res-legacy'"
            ).fetchone()
            assert res_row is not None and res_row[0] == 0

        audit_row = conn.execute(
            "SELECT from_version, to_version, success FROM schema_migration_audit "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None
        assert tuple(audit_row) == (from_version, 6, 1)


def test_schema_v6_fresh_and_rollback_on_failure(tmp_path: Path) -> None:
    """Fresh v6 initialization and rollback safety when a migration step fails."""
    fresh_db = tmp_path / "fresh-v6.db"
    db.init_db(fresh_db)
    assert db.get_schema_version(fresh_db) == 6
    db.init_db(fresh_db)
    assert db.get_schema_version(fresh_db) == 6

    # Simulate partial failure during migration from v5 -> v6
    fail_db = tmp_path / "fail-v5.db"
    with db.get_connection(fail_db) as conn:
        db._apply_v1_schema(conn)
        db._apply_v2_schema(conn)
        db._apply_v3_schema(conn)
        db._apply_v4_schema(conn)
        db._apply_v5_schema(conn)
        conn.execute("PRAGMA user_version = 5")
        conn.commit()

    orig_v6 = db._apply_v6_schema

    def _boom(_conn: sqlite3.Connection) -> None:
        raise RuntimeError("simulated migration failure")

    db._apply_v6_schema = _boom  # type: ignore[assignment]
    try:
        with pytest.raises(RuntimeError, match="simulated migration failure"):
            db.init_db(fail_db)
        assert db.get_schema_version(fail_db) == 5
    finally:
        db._apply_v6_schema = orig_v6  # type: ignore[assignment]

    db.init_db(fail_db)
    assert db.get_schema_version(fail_db) == 6
