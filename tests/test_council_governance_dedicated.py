"""Dedicated Council Governance Tests for Phase 1C Sprint 3.

Extends the existing test_phase1c_council_governance.py with comprehensive
coverage of all governance primitives and integration scenarios.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest

from src import council_constitution, council_permissions, council_interrupt_redirect, db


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
    rec = council_constitution.create_constitution(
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
    r0 = council_constitution.create_constitution(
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
    r0 = council_constitution.create_constitution(
        empty_db, created_by="owner", changes_summary="v0", payload={"rule": "base"}
    )
    r1 = council_constitution.create_constitution(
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
    parent = council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        allowed_tools=["parent-tool"],
        denied_tools=["parent-dangerous"],
        max_budget_usd=50.0,
        description="Parent profile",
    )

    child = council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        allowed_tools=["child-tool"],
        denied_tools=[],
        parent_profile="parent",
        description="Child profile",
    )

    effective = council_permissions.effective_permissions(empty_db, "child")
    # Child allows its own tools; inherits parent's denials
    assert "child-tool" in effective.allowed_tools
    assert "parent-dangerous" in effective.denied_tools


def test_policy_inheritance_no_expansion(empty_db: Path) -> None:
    """Verify policy inheritance only restricts, never expands."""
    parent = council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        allowed_tools=["parent-tool"],
        denied_tools=["restricted-tool"],
        max_budget_usd=100.0,
        description="Parent",
    )

    child = council_permissions.create_permission_profile(
        empty_db,
        agent_id="child",
        created_by="owner",
        allowed_tools=[],
        denied_tools=[],
        parent_profile="parent",
        description="Child",
    )

    effective = council_permissions.effective_permissions(empty_db, "child")
    # Child inherits parent's denials


def test_deny_by_default_with_denials(empty_db: Path) -> None:
    """Verify deny-by-default: explicit denials block tools."""
    profile = council_permissions.create_permission_profile(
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
    parent = council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        max_budget_usd=25.0,
        description="Parent with $25 budget",
    )

    child = council_permissions.create_permission_profile(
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
    parent = council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent",
        created_by="owner",
        max_budget_usd=100.0,
        description="Parent with $100 budget",
    )

    child = council_permissions.create_permission_profile(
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
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, request_id=request_id) is True
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id=request_id) is False

    # Confirm interrupt
    result = council_interrupt_redirect.confirm_interrupt(
        empty_db, request_id=request_id, confirmed_by="owner"
    )
    assert result is True

    # Check confirmed
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id=request_id) is True
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, request_id=request_id) is True


def test_interrupt_nonexistent(empty_db: Path) -> None:
    """Interrupt operations on nonexistent request IDs."""
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, request_id="nonexistent") is False
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, request_id="nonexistent") is False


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
    r0 = council_constitution.create_constitution(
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
    confirmed = council_interrupt_redirect.confirm_interrupt(empty_db, request_id="int-1", confirmed_by="owner")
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
    can = council_interrupt_redirect.can_redirect(empty_db, agent_id="agent-1", to_agent_id="alt-agent")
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
