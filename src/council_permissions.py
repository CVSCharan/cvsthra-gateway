"""Per-agent permission profiles and policy inheritance.

Provides:
  - Tool allow/deny lists per agent.
  - Model allow/deny lists per agent.
  - Provider allow/deny lists per agent.
  - Policy inheritance: higher-level policies restrict, never expand.
  - Deny-by-default execution boundary.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

__all__ = [
    "PermissionProfile",
    "DENY_BY_DEFAULT",
    "create_permission_profile",
    "load_permission_profile",
    "list_permission_profiles",
    "delete_permission_profile",
    "effective_permissions",
    "is_tool_allowed",
    "is_model_allowed",
    "is_provider_allowed",
    "is_action_allowed",
]

DENY_BY_DEFAULT = True


class PermissionProfile:
    """Immutable permission profile for an agent."""

    def __init__(
        self,
        agent_id: str,
        allowed_tools: Optional[List[str]] = None,
        denied_tools: Optional[List[str]] = None,
        allowed_models: Optional[List[str]] = None,
        denied_models: Optional[List[str]] = None,
        allowed_providers: Optional[List[str]] = None,
        denied_providers: Optional[List[str]] = None,
        allowed_actions: Optional[List[str]] = None,
        denied_actions: Optional[List[str]] = None,
        max_budget_usd: Optional[float] = None,
        max_runtime_seconds: Optional[int] = None,
        parent_profile: Optional[str] = None,
        description: str = "",
    ):
        self.agent_id = agent_id
        self.allowed_tools = set(allowed_tools or [])
        self.denied_tools = set(denied_tools or [])
        self.allowed_models = set(allowed_models or [])
        self.denied_models = set(denied_models or [])
        self.allowed_providers = set(allowed_providers or [])
        self.denied_providers = set(denied_providers or [])
        self.allowed_actions = set(allowed_actions or [])
        self.denied_actions = set(denied_actions or [])
        self.max_budget_usd = max_budget_usd
        self.max_runtime_seconds = max_runtime_seconds
        self.parent_profile = parent_profile
        self.description = description
        self.created_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "allowed_tools": sorted(self.allowed_tools),
            "denied_tools": sorted(self.denied_tools),
            "allowed_models": sorted(self.allowed_models),
            "denied_models": sorted(self.denied_models),
            "allowed_providers": sorted(self.allowed_providers),
            "denied_providers": sorted(self.denied_providers),
            "allowed_actions": sorted(self.allowed_actions),
            "denied_actions": sorted(self.denied_actions),
            "max_budget_usd": self.max_budget_usd,
            "max_runtime_seconds": self.max_runtime_seconds,
            "parent_profile": self.parent_profile,
            "description": self.description,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PermissionProfile":
        return cls(
            agent_id=data["agent_id"],
            allowed_tools=data.get("allowed_tools", []),
            denied_tools=data.get("denied_tools", []),
            allowed_models=data.get("allowed_models", []),
            denied_models=data.get("denied_models", []),
            allowed_providers=data.get("allowed_providers", []),
            denied_providers=data.get("denied_providers", []),
            allowed_actions=data.get("allowed_actions", []),
            denied_actions=data.get("denied_actions", []),
            max_budget_usd=data.get("max_budget_usd"),
            max_runtime_seconds=data.get("max_runtime_seconds"),
            parent_profile=data.get("parent_profile"),
            description=data.get("description", ""),
        )


def _init_permissions_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS permission_profiles (
            agent_id TEXT PRIMARY KEY,
            profile_json TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """
    )


def create_permission_profile(
    db_path: Path,
    *,
    agent_id: str,
    created_by: str,
    allowed_tools: Optional[List[str]] = None,
    denied_tools: Optional[List[str]] = None,
    allowed_models: Optional[List[str]] = None,
    denied_models: Optional[List[str]] = None,
    allowed_providers: Optional[List[str]] = None,
    denied_providers: Optional[List[str]] = None,
    allowed_actions: Optional[List[str]] = None,
    denied_actions: Optional[List[str]] = None,
    max_budget_usd: Optional[float] = None,
    max_runtime_seconds: Optional[int] = None,
    parent_profile: Optional[str] = None,
    description: str = "",
) -> PermissionProfile:
    profile = PermissionProfile(
        agent_id=agent_id,
        allowed_tools=allowed_tools,
        denied_tools=denied_tools,
        allowed_models=allowed_models,
        denied_models=denied_models,
        allowed_providers=allowed_providers,
        denied_providers=denied_providers,
        allowed_actions=allowed_actions,
        denied_actions=denied_actions,
        max_budget_usd=max_budget_usd,
        max_runtime_seconds=max_runtime_seconds,
        parent_profile=parent_profile,
        description=description,
    )
    conn = sqlite3.connect(str(db_path))
    try:
        _init_permissions_table(conn)
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT OR REPLACE INTO permission_profiles
            (agent_id, profile_json, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                agent_id,
                json.dumps(profile.to_dict(), sort_keys=True),
                created_by,
                profile.created_at,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return profile


def load_permission_profile(db_path: Path, agent_id: str) -> Optional[PermissionProfile]:
    conn = sqlite3.connect(str(db_path))
    try:
        _init_permissions_table(conn)
        row = conn.execute(
            "SELECT profile_json FROM permission_profiles WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        if row is None:
            return None
        return PermissionProfile.from_dict(json.loads(row[0]))
    finally:
        conn.close()


def list_permission_profiles(db_path: Path) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        _init_permissions_table(conn)
        rows = conn.execute("SELECT agent_id FROM permission_profiles ORDER BY agent_id").fetchall()
        return [row[0] for row in rows]
    finally:
        conn.close()


def delete_permission_profile(db_path: Path, agent_id: str) -> bool:
    conn = sqlite3.connect(str(db_path))
    try:
        _init_permissions_table(conn)
        cursor = conn.execute("DELETE FROM permission_profiles WHERE agent_id = ?", (agent_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def effective_permissions(
    db_path: Path,
    agent_id: str,
    *,
    default_allowed_tools: Optional[Set[str]] = None,
    default_allowed_models: Optional[Set[str]] = None,
    default_allowed_providers: Optional[Set[str]] = None,
    default_allowed_actions: Optional[Set[str]] = None,
) -> PermissionProfile:
    """Compute effective permissions with inheritance."""
    profile = load_permission_profile(db_path, agent_id)
    if profile is None:
        return PermissionProfile(
            agent_id=agent_id,
            allowed_tools=[],
            denied_tools=[],
            allowed_models=[],
            denied_models=[],
            allowed_providers=[],
            denied_providers=[],
            allowed_actions=[],
            denied_actions=[],
            max_budget_usd=None,
            max_runtime_seconds=None,
        )

    if not profile.parent_profile:
        return profile

    parent = load_permission_profile(db_path, profile.parent_profile)
    if parent is None:
        return profile

    effective = PermissionProfile(
        agent_id=agent_id,
        allowed_tools=(set(profile.allowed_tools) if profile.allowed_tools else set(parent.allowed_tools)),
        denied_tools=set(profile.denied_tools) | set(parent.denied_tools),
        allowed_models=(set(profile.allowed_models) if profile.allowed_models else set(parent.allowed_models)),
        denied_models=set(profile.denied_models) | set(parent.denied_models),
        allowed_providers=(set(profile.allowed_providers) if profile.allowed_providers else set(parent.allowed_providers)),
        denied_providers=set(profile.denied_providers) | set(parent.denied_providers),
        allowed_actions=(set(profile.allowed_actions) if profile.allowed_actions else set(parent.allowed_actions)),
        denied_actions=set(profile.denied_actions) | set(parent.denied_actions),
        max_budget_usd=min(
            profile.max_budget_usd or float("inf"),
            parent.max_budget_usd or float("inf")
        ) if (profile.max_budget_usd is not None or parent.max_budget_usd is not None) else None,
        max_runtime_seconds=min(
            profile.max_runtime_seconds or float("inf"),
            parent.max_runtime_seconds or float("inf")
        ) if (profile.max_runtime_seconds is not None or parent.max_runtime_seconds is not None) else None,
        parent_profile=profile.parent_profile,
        description=f"{parent.description} → {profile.description}",
    )
    effective.created_at = profile.created_at
    return effective


def is_tool_allowed(effective: PermissionProfile, tool: str) -> bool:
    if effective.allowed_tools and tool not in effective.allowed_tools:
        return False
    if tool in effective.denied_tools:
        return False
    return True


def is_model_allowed(effective: PermissionProfile, model: str) -> bool:
    if effective.allowed_models and model not in effective.allowed_models:
        return False
    if model in effective.denied_models:
        return False
    return True


def is_provider_allowed(effective: PermissionProfile, provider: str) -> bool:
    if effective.allowed_providers and provider not in effective.allowed_providers:
        return False
    if provider in effective.denied_providers:
        return False
    return True


def is_action_allowed(effective: PermissionProfile, action: str) -> bool:
    if effective.allowed_actions and action not in effective.allowed_actions:
        return False
    if action in effective.denied_actions:
        return False
    return True
