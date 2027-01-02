"""Phase 1C Sprint 3 (1C-03): Council Governance Governance tests."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src import council_constitution, council_interrupt_redirect, council_permissions

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def empty_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "council_test.db"
    return db_path


@pytest.fixture
def populated_db(empty_db: Path) -> Path:
    """Create a constitution and permission profile."""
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


# ---------------------------------------------------------------------------
# Constitution Tests
# ---------------------------------------------------------------------------


def test_constitution_creation(empty_db: Path) -> None:
    """Test new constitution creation."""
    record = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Initial",
        payload={"version": 0},
    )
    assert record.version == 0
    assert record.created_by == "owner"
    assert len(record.sha256_hash) == 64  # SHA-256 hex length

    history = council_constitution.get_constitution_history(empty_db)
    assert len(history) == 1
    assert history[0].version == 0


def test_constitution_increment(empty_db: Path) -> None:
    """Test incrementing constitution versions."""
    r0 = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="v0",
        payload={"rule": "allow_all"},
    )
    assert r0.version == 0

    r1 = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="v1",
        payload={"rule": "deny_by_default"},
    )
    assert r1.version == 1
    assert r1.parent_version == 0


def test_constitution_integrity_verification(empty_db: Path) -> None:
    """Test SHA-256 integrity verification."""
    council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Integrity test",
        payload={"key": "value"},
    )
    valid = council_constitution.verify_constitution_integrity(empty_db)
    assert valid is True


def test_constitution_immutability_after_save(empty_db: Path) -> None:
    """Test that saved constitution has computed hash, not empty."""
    record = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Test",
        payload={"test": True},
    )
    assert record.sha256_hash != ""
    loaded = council_constitution.load_constitution(empty_db, record.version)
    assert loaded.sha256_hash == record.sha256_hash


def test_constitution_with_parent_version(empty_db: Path) -> None:
    """Test parent_version chain."""
    r0 = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Base",
        payload={"base": True},
    )
    r1 = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Extended",
        payload={"base": True, "extended": True},
    )
    assert r0.parent_version is None
    assert r1.parent_version == 0


# ---------------------------------------------------------------------------
# Permission Profile Tests
# ---------------------------------------------------------------------------


def test_permission_profile_creation(populated_db: Path) -> None:
    """Test creating a permission profile."""
    profile = council_permissions.create_permission_profile(
        populated_db,
        agent_id="test-agent",
        created_by="owner",
        allowed_tools=["tool-1", "tool-2"],
        denied_tools=["dangerous"],
        allowed_models=["model-1"],
        denied_models=["model-dangerous"],
        description="Test profile",
    )
    assert profile.agent_id == "test-agent"
    assert "tool-1" in profile.allowed_tools
    assert "dangerous" in profile.denied_tools


def test_permission_profile_load(empty_db: Path) -> None:
    """Test loading a permission profile."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="loader-test",
        created_by="owner",
        allowed_tools=["read", "write"],
    )
    loaded = council_permissions.load_permission_profile(empty_db, "loader-test")
    assert loaded is not None
    assert loaded.agent_id == "loader-test"
    assert "read" in loaded.allowed_tools


def test_permission_profile_delete(empty_db: Path) -> None:
    """Test deleting a permission profile."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="delete-me",
        created_by="owner",
    )
    deleted = council_permissions.delete_permission_profile(empty_db, "delete-me")
    assert deleted is True
    loaded = council_permissions.load_permission_profile(empty_db, "delete-me")
    assert loaded is None


def test_permission_profile_list(empty_db: Path) -> None:
    """Test listing all permission profiles."""
    council_permissions.create_permission_profile(empty_db, agent_id="agent-1", created_by="owner")
    council_permissions.create_permission_profile(empty_db, agent_id="agent-2", created_by="owner")
    agents = council_permissions.list_permission_profiles(empty_db)
    assert "agent-1" in agents
    assert "agent-2" in agents


# ---------------------------------------------------------------------------
# Permission Enforcement Tests
# ---------------------------------------------------------------------------


def test_deny_by_default_tool(empty_db: Path) -> None:
    """Test deny-by-default when allowlist is empty vs explicit."""
    profile = council_permissions.PermissionProfile(
        agent_id="deny-test",
        allowed_tools=[],
        denied_tools=[],
    )
    allowed = council_permissions.is_tool_allowed(profile, "any-tool")
    assert allowed is False  # Deny-by-default: empty allowlist denies all

    profile2 = council_permissions.PermissionProfile(
        agent_id="deny-test-2",
        allowed_tools=["only-this"],
        denied_tools=[],
    )
    assert council_permissions.is_tool_allowed(profile2, "only-this") is True
    assert council_permissions.is_tool_allowed(profile2, "other-tool") is False


def test_deny_specific_tool(populated_db: Path) -> None:
    """Test explicitly denying a specific tool."""
    eff = council_permissions.effective_permissions(populated_db, "admin")
    allowed = council_permissions.is_tool_allowed(eff, "tool-a")
    assert allowed is True  # In allowlist

    denied = council_permissions.is_tool_allowed(eff, "dangerous")
    assert denied is False  # In denylist


def test_deny_by_default_model(empty_db: Path) -> None:
    """Test deny-by-default for models."""
    profile = council_permissions.PermissionProfile(
        agent_id="model-deny-test",
        allowed_models=["allowed-model"],
        denied_models=["blocked-model"],
    )
    assert council_permissions.is_model_allowed(profile, "allowed-model") is True
    assert council_permissions.is_model_allowed(profile, "blocked-model") is False
    assert council_permissions.is_model_allowed(profile, "unknown-model") is False


def test_deny_by_default_provider(empty_db: Path) -> None:
    """Test deny-by-default for providers."""
    profile = council_permissions.PermissionProfile(
        agent_id="provider-test",
        allowed_providers=["provider-1"],
        denied_providers=["provider-bad"],
    )
    assert council_permissions.is_provider_allowed(profile, "provider-1") is True
    assert council_permissions.is_provider_allowed(profile, "provider-bad") is False
    assert council_permissions.is_provider_allowed(profile, "unknown") is False


def test_deny_by_default_action(empty_db: Path) -> None:
    """Test deny-by-default for actions."""
    profile = council_permissions.PermissionProfile(
        agent_id="action-test",
        allowed_actions=["action-a", "action-b"],
        denied_actions=["action-dangerous"],
    )
    assert council_permissions.is_action_allowed(profile, "action-a") is True
    assert council_permissions.is_action_allowed(profile, "action-dangerous") is False
    assert council_permissions.is_action_allowed(profile, "action-unknown") is False


# ---------------------------------------------------------------------------
# Policy Inheritance Tests
# ---------------------------------------------------------------------------


def test_policy_inheritance_parent_restricts(empty_db: Path) -> None:
    """Test that parent restrictions always apply."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="parent-agent",
        created_by="owner",
        allowed_tools=["safe-tool"],
        denied_tools=["parent-banned"],
        max_budget_usd=10.0,
        description="Parent",
    )
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="child-agent",
        created_by="owner",
        parent_profile="parent-agent",
        allowed_tools=["safe-tool", "child-tool"],
        max_budget_usd=20.0,  # Child wants more budget
        description="Child",
    )

    child_eff = council_permissions.effective_permissions(empty_db, "child-agent")
    # Parent deny should still apply
    assert council_permissions.is_tool_allowed(child_eff, "parent-banned") is False
    # Parent allow still applies
    assert council_permissions.is_tool_allowed(child_eff, "safe-tool") is True
    # Child cannot expand parent's allowlist (intersection only)
    assert council_permissions.is_tool_allowed(child_eff, "child-tool") is False
    # Child cannot expand parent's budget
    assert child_eff.max_budget_usd == 10.0


def test_policy_inheritance_merge_denials(empty_db: Path) -> None:
    """Test that denials are merged (union of parent and child denials)."""
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="inherit-parent",
        created_by="owner",
        denied_tools=["parent-denied-1", "parent-denied-2"],
        description="Inherit parent",
    )
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="inherit-child",
        created_by="owner",
        parent_profile="inherit-parent",
        denied_tools=["child-denied"],
        description="Inherit child",
    )

    child_eff = council_permissions.effective_permissions(empty_db, "inherit-child")
    # All denials from both parent and child apply
    assert council_permissions.is_tool_allowed(child_eff, "parent-denied-1") is False
    assert council_permissions.is_tool_allowed(child_eff, "parent-denied-2") is False
    assert council_permissions.is_tool_allowed(child_eff, "child-denied") is False


def test_policy_inheritance_no_parent(populated_db: Path) -> None:
    """Test that agent without parent inherits nothing."""
    profile = council_permissions.PermissionProfile(
        agent_id="no-parent",
        allowed_tools=["tool-x"],
    )
    assert profile.parent_profile is None
    assert council_permissions.is_tool_allowed(profile, "tool-x") is True


# ---------------------------------------------------------------------------
# Interrupt / Redirect Tests
# ---------------------------------------------------------------------------


def test_interrupt_request_and_confirm(empty_db: Path) -> None:
    """Test interrupt request and confirmation lifecycle."""
    req = council_interrupt_redirect.record_interrupt_request(
        empty_db,
        request_id="interrupt-1",
        task_id="task-1",
        run_id="run-1",
        requested_by="admin",
        reason="Policy violation",
    )
    assert req.request_id == "interrupt-1"
    assert req.confirmed is False

    confirmed = council_interrupt_redirect.confirm_interrupt(
        empty_db, request_id="interrupt-1", confirmed_by="owner"
    )
    assert confirmed is True

    is_conf = council_interrupt_redirect.is_interrupt_confirmed(empty_db, "interrupt-1")
    assert is_conf is True


def test_interrupt_requested_before_confirm(empty_db: Path) -> None:
    """Test interrupt is requested (but not confirmed) at first."""
    council_interrupt_redirect.record_interrupt_request(
        empty_db,
        request_id="interrupt-2",
        task_id="task-2",
        run_id="run-2",
        requested_by="admin",
        reason="Test",
    )
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, "interrupt-2") is True
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, "interrupt-2") is False


def test_interrupt_nonexistent(empty_db: Path) -> None:
    """Test interrupt state for non-existent request."""
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, "nonexistent") is False
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, "nonexistent") is False


def test_redirect_record(populated_db: Path) -> None:
    """Test redirect recording."""
    redirect = council_interrupt_redirect.record_redirect(
        populated_db,
        redirect_id="redirect-1",
        from_task_id="task-1",
        to_agent_id="agent-2",
        to_model="model-y",
        reason="Resource conflict",
        approved_by="owner",
    )
    assert redirect.redirect_id == "redirect-1"
    assert redirect.to_agent_id == "agent-2"
    assert redirect.to_model == "model-y"


def test_can_redirect_without_profile(empty_db: Path) -> None:
    """Test redirect is denied when no permission profile exists."""
    can_redir = council_interrupt_redirect.can_redirect(
        empty_db,
        agent_id="no-profile-agent",
        to_agent_id="target-agent",
    )
    assert can_redir is False


# ---------------------------------------------------------------------------
# Security / Secret Scanning Tests
# ---------------------------------------------------------------------------


def test_no_secrets_in_constitution_payload(empty_db: Path) -> None:
    """Test that constitution payload doesn't leak secrets."""
    record = council_constitution.create_constitution(
        empty_db,
        created_by="admin",
        changes_summary="Test payload",
        payload={"allowed_tools": ["safe-tool"]},
    )
    # Verify no API keys or tokens in payload
    payload_str = str(record.payload)
    assert not re.search(r"sk-or-v1-[A-Za-z0-9_-]{20,}", payload_str)
    assert not re.search(r"gh[pousr]_[A-Za-z0-9]{20,}", payload_str)
    assert not re.search(
        r"(api[_-]?key|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_-]{6,}", payload_str
    )


def test_redaction_pattern_coverage(empty_db: Path) -> None:
    """Test that redaction patterns cover common secret formats."""
    patterns = [
        ("sk-or-v1-test123456789", True),
        ("ghp_abcdefghij1234567890", True),
        ("OPENAI_API_KEY=secret123456", True),
        ("normal text", False),
    ]
    from src.agent_runtime import _SECRET_PATTERNS

    for test_str, should_match in patterns:
        matched = any(pat.search(test_str) for pat in _SECRET_PATTERNS)
        assert matched == should_match, f"Pattern match for '{test_str}'"


# ---------------------------------------------------------------------------
# Integration: Full Governance Flow
# ---------------------------------------------------------------------------


def test_full_governance_flow(empty_db: Path) -> None:
    """Test complete governance flow: constitution → profiles → interrupt → redirect."""
    # 1. Create constitution
    rec = council_constitution.create_constitution(
        empty_db,
        created_by="owner",
        changes_summary="Initial governance rules",
        payload={"max_agents": 3, "deny_by_default": True},
    )
    assert rec.version == 0

    # 2. Create agent permission profile
    council_permissions.create_permission_profile(
        empty_db,
        agent_id="governed-agent",
        created_by="owner",
        allowed_tools=["tool-read", "tool-list"],
        denied_tools=[],
        allowed_models=["model-safe"],
        denied_models=["model-risky"],
        max_budget_usd=5.0,
        description="Governed agent",
    )

    # 3. Verify enforcement
    eff = council_permissions.effective_permissions(empty_db, "governed-agent")
    assert council_permissions.is_tool_allowed(eff, "tool-read") is True
    assert council_permissions.is_tool_allowed(eff, "tool-exec") is False  # Not in allowlist
    assert council_permissions.is_model_allowed(eff, "model-safe") is True
    assert council_permissions.is_model_allowed(eff, "model-risky") is False

    # 4. Record interrupt
    council_interrupt_redirect.record_interrupt_request(
        empty_db,
        request_id="gov-interrupt-1",
        task_id="governance-task",
        run_id="governance-run",
        requested_by="owner",
        reason="Budget exceeded",
    )
    assert council_interrupt_redirect.is_interrupt_requested(empty_db, "gov-interrupt-1") is True

    # 5. Confirm interrupt
    council_interrupt_redirect.confirm_interrupt(
        empty_db, request_id="gov-interrupt-1", confirmed_by="owner"
    )
    assert council_interrupt_redirect.is_interrupt_confirmed(empty_db, "gov-interrupt-1") is True

    # 6. Record redirect
    redirect = council_interrupt_redirect.record_redirect(
        empty_db,
        redirect_id="gov-redirect-1",
        from_task_id="governance-task",
        to_agent_id="backup-agent",
        to_model="model-backup",
        reason="Agent suspended",
        approved_by="owner",
    )
    assert redirect.to_agent_id == "backup-agent"


def test_constitution_history_tracking(empty_db: Path) -> None:
    """Test that constitution history is properly tracked."""
    for i in range(3):
        council_constitution.create_constitution(
            empty_db,
            created_by="owner",
            changes_summary=f"Version {i}",
            payload={"version": i, "timestamp": f"2026-01-01T{i:02d}:00:00Z"},
        )

    history = council_constitution.get_constitution_history(empty_db)
    assert len(history) == 3
    assert history[0].version == 0
    assert history[1].version == 1
    assert history[2].version == 2
    assert history[1].parent_version == 0
    assert history[2].parent_version == 1
